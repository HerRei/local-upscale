import { available } from './comingSoon';
import { formatNumber, translate, type MessageKey, type Translator } from './i18n';
import { modelVariantLabel } from './modelCopy';
import type { Fit } from './plan';
import type {
  CapabilityInfo,
  DeviceInfo,
  EditModel,
  EditPlacement,
  EditSetup,
  EditSpeed,
  ModelFile,
  UiSettings,
} from './types';

export const EDIT_GIB = 1024 ** 3;
const EDIT_MIB = 1024 ** 2;
const MAC_TIERS = [16, 24, 32, 36, 48, 64, 96, 128];
const GPU_TIERS = [4, 6, 8, 12, 16, 20, 24, 32, 48];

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
    summary: 'Fast 4-step editor · Apache-2.0',
  },
  {
    id: 'mage-flow-edit-turbo',
    label: 'Mage-Flow-Edit-Turbo',
    // The catalog marks the bundle `cpu_only`: it runs on the CPU on every computer, as its
    // GPU output was wrong on Metal and under Vulkan.
    summary: '4-step editor (CPU only) · MIT',
  },
  {
    id: 'flux-3-image-klein',
    label: 'FLUX.3 Image Klein',
    summary: '16-step distilled editor · FLUX Kommunity v1.0 (<$5M rev)',
  },
  {
    id: 'kandinsky-5-i2i-lite',
    label: 'Kandinsky 5.0 I2I Lite',
    summary: '28-step prompted editor (Labs · INT8) · MIT & Apache-2.0',
  },
];

export interface CustomEditFamilySpec {
  id: string;
  label: string;
  summary: string;
  needsVision: boolean;
  defaultSteps: number;
  cfgScale: number;
  cpuOnly?: boolean;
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
    cpuOnly: false,
  },
  {
    id: 'qwen-image-2.1',
    label: 'Qwen Image 2.1',
    summary: 'Edits a photo with Qwen Image 2.1',
    needsVision: true,
    defaultSteps: 40,
    cfgScale: 6.0,
    cpuOnly: false,
  },
  {
    id: 'flux2-klein',
    label: 'FLUX.2 klein',
    summary: 'Fast 4-step editor',
    needsVision: false,
    defaultSteps: 4,
    cfgScale: 1.0,
    cpuOnly: false,
  },
  {
    id: 'flux3-klein',
    label: 'FLUX.3 Image Klein',
    summary: '16-step distilled editor',
    needsVision: false,
    defaultSteps: 16,
    cfgScale: 1.0,
    cpuOnly: false,
  },
  {
    id: 'mage-flow-edit-turbo',
    label: 'Mage-Flow-Edit-Turbo',
    summary: '4-step editor (CPU only)',
    needsVision: true,
    defaultSteps: 4,
    cfgScale: 1.0,
    cpuOnly: true,
  },
];

export function customEditFamilySpec(family: string): CustomEditFamilySpec {
  return CUSTOM_EDIT_FAMILIES.find((item) => item.id === family) ?? CUSTOM_EDIT_FAMILIES[0];
}

export type CustomEditRole = 'diffusion' | 'text_encoder' | 'vision' | 'vae';

/**
 * Working buffers for one edit at `limit` px, matching `edit_memory.activation_memory` and
 * `editing.rs::activation_memory` (1.5 GiB on unified/CPU-only, 1.0 GiB on discrete GPU host,
 * scaled by `(limit / 512)^2`).
 */
export function editActivationMemory(unified: boolean, limit: number): number {
  const base = (unified ? 1.5 : 1.0) * EDIT_GIB;
  return Math.floor(base * (limit / 512) ** 2);
}

function roleBytes(files: readonly Pick<ModelFile, 'role' | 'size_bytes'>[], role: string): number {
  return files.filter((file) => file.role === role).reduce((sum, file) => sum + file.size_bytes, 0);
}

/**
 * Host memory peak (without OS reserve) from custom file sizes, matching
 * `edit_memory.estimate_edit_memory` and `editing.rs::estimate_edit_memory`.
 */
function estimateCustomFilesMemory(
  files: readonly Pick<ModelFile, 'role' | 'size_bytes'>[],
  unified: boolean,
  limit: number,
): number {
  const conditioning = roleBytes(files, 'text_encoder') + roleBytes(files, 'vision');
  const sampling =
    roleBytes(files, 'vae') +
    editActivationMemory(unified, limit) +
    (unified ? roleBytes(files, 'diffusion') : 0);
  return Math.floor(Math.max(conditioning, sampling) * 1.1);
}

/**
 * Build a synthetic `EditModel` from chosen custom file sizes before saving, using the exact
 * tier and 512 px peak rules of `editing.rs::custom_edit_model` and `edit_memory.py`.
 */
export function customEditPreviewModel(
  family: string,
  sizes: Partial<Record<CustomEditRole, number>>,
): EditModel {
  const spec = customEditFamilySpec(family);
  const roles: CustomEditRole[] = spec.needsVision
    ? ['diffusion', 'text_encoder', 'vision', 'vae']
    : ['diffusion', 'text_encoder', 'vae'];
  const files: ModelFile[] = roles.map((role) => ({
    role,
    filename: role,
    size_bytes: Math.max(0, Math.floor(sizes[role] ?? 0)),
    sha256: '',
    download_url: '',
  }));
  const diffusion = roleBytes(files, 'diffusion');
  const vae = roleBytes(files, 'vae');
  const needed = estimateCustomFilesMemory(files, true, 512);
  const sampling = diffusion + vae + editActivationMemory(true, 512);

  let minUnified = MAC_TIERS.find((tier) => {
    const bytes = tier * EDIT_GIB;
    return (
      needed + editReserve(bytes, true) <= Math.floor(bytes * 0.7) &&
      sampling <= Math.floor(bytes * 0.6)
    );
  });
  if (minUnified === undefined) {
    const a = Math.ceil((needed + 2 * EDIT_GIB) / 0.7 / EDIT_GIB);
    const b = Math.ceil(sampling / 0.6 / EDIT_GIB);
    const c = Math.ceil(needed / 0.6 / EDIT_GIB);
    minUnified = Math.max(MAC_TIERS[MAC_TIERS.length - 1], a, b, c);
  }

  let minVram = GPU_TIERS.find((tier) => diffusion <= Math.floor(tier * EDIT_GIB * 0.87));
  if (minVram === undefined) {
    minVram = Math.max(GPU_TIERS[GPU_TIERS.length - 1], Math.ceil(diffusion / (0.87 * EDIT_GIB)));
  }

  return {
    model_id: '__custom__',
    name: 'Your edit model',
    family: spec.id,
    quantization: 'Custom',
    files,
    min_unified_memory_gb: minUnified,
    min_vram_gb: minVram,
    cpu_only: Boolean(spec.cpuOnly),
    peak_unified_bytes: needed,
    default_steps: spec.defaultSteps,
    cfg_scale: spec.cfgScale,
    license_name: 'Your own file',
    license_url: '',
    source_url: '',
    terms_acceptance_required: false,
    automated_download_allowed: false,
    installed: true,
    total_size_bytes: files.reduce((sum, file) => sum + file.size_bytes, 0),
  };
}

export const EDIT_FIT_LABELS: Record<Fit, string> = {
  runs: 'Fits this computer',
  heavy: 'Needs most of the memory',
  too_heavy: 'Too heavy for this computer',
  unknown: '',
};

const EDIT_FIT_KEYS: Partial<Record<Fit, MessageKey>> = {
  runs: 'modelLibrary.edit.fit.runs',
  heavy: 'modelLibrary.edit.fit.heavy',
  too_heavy: 'modelLibrary.edit.fit.tooHeavy',
};

export function editFitLabel(fit: Fit, tr: Translator = translate): string {
  const key = EDIT_FIT_KEYS[fit];
  return key ? tr(key) : '';
}

const EDIT_FAMILY_SUMMARY_KEYS: Record<string, MessageKey> = {
  'qwen-image-edit-2511': 'modelLibrary.edit.familySummary.qwen2511',
  'qwen-image-2.1': 'modelLibrary.edit.familySummary.qwen21',
  'flux2-klein-4b': 'modelLibrary.edit.familySummary.flux2',
  'flux2-klein': 'modelLibrary.edit.familySummary.flux2',
  'flux-3-image-klein': 'modelLibrary.edit.familySummary.flux3',
  'flux3-klein': 'modelLibrary.edit.familySummary.flux3',
  'mage-flow-edit-turbo': 'modelLibrary.edit.familySummary.mageFlow',
  'kandinsky-5-i2i-lite': 'modelLibrary.edit.familySummary.kandinsky5',
};

/**
 * A plain name for a quantization. People choose between sizes, not GGUF
 * formats; the technical name stays in the library's details.
 */
export function editVariantName(
  model: Pick<EditModel, 'quantization' | 'variant_name'>,
  tr: Translator = translate,
): string {
  if (model.variant_name) return modelVariantLabel(model.variant_name, tr);
  const bits = Number(/^Q(\d)/i.exec(model.quantization)?.[1] ?? 0);
  if (bits >= 8) return tr('modelCatalog.variant.fullDetail');
  if (bits >= 5) return tr('modelCatalog.variant.highDetail');
  if (bits === 4) return tr('modelLibrary.creativity.balanced');
  return bits ? tr('modelCatalog.variant.compact') : model.quantization;
}

export function editFamilyLabel(family: string): string {
  return (
    EDIT_FAMILIES.find((candidate) => candidate.id === family)?.label ??
    CUSTOM_EDIT_FAMILIES.find((candidate) => candidate.id === family)?.label ??
    family
  );
}

export function editFamilySummary(family: string, tr: Translator = translate): string {
  const key = EDIT_FAMILY_SUMMARY_KEYS[family];
  if (key) return tr(key);
  return (
    EDIT_FAMILIES.find((candidate) => candidate.id === family)?.summary.split(' · ')[0] ??
    CUSTOM_EDIT_FAMILIES.find((candidate) => candidate.id === family)?.summary ??
    ''
  );
}

/** Editing runs natively on Apple Silicon (Metal) or a CUDA/ROCm card; never on the CPU. */
export function editingDevices(
  capabilities: CapabilityInfo,
  model?: Pick<EditModel, 'cpu_only'>,
): DeviceInfo[] {
  return capabilities.devices.filter((device) =>
    model?.cpu_only ? device.id === 'cpu' : editGpuDevice(device),
  );
}

export function editGpuDevice(device: DeviceInfo): boolean {
  return device.id === 'mps' || (!device.is_integrated && /^cuda(?::\d+)?$/.test(device.id));
}

export const EDIT_PREVIEW_FEATURE = 'edit_memory_preview';
export const EDIT_USER_LORAS_FEATURE = 'edit_user_loras';
export const MAX_USER_LORAS = 6;
const LORA_UNIFIED_SHARE = 2.14;

export function editUserLoraBytes(
  loras: readonly Pick<import('./types').EditUserLora, 'size_bytes' | 'missing'>[] | undefined,
): number {
  if (!loras?.length) return 0;
  return loras.reduce(
    (sum, lora) => sum + (lora.missing ? 0 : Math.max(0, lora.size_bytes || 0)),
    0,
  );
}

export interface EditPreviewCandidate {
  model_id: string;
  max_dimension: number;
  speed: EditSpeed;
  edit_text_encoder: EditExpertState['textEncoder'];
  edit_vae: EditExpertState['vae'];
  edit_vram_limit_mb: number;
  edit_allow_any_size: boolean;
  edit_allow_over_minimum: boolean;
  /** Expand (Labs): the host adds LocalSR Photo S's path, the engine counts its memory. */
  expand?: true;
  /** Host-owned user LoRA ids; the host resolves sizes for native sd-cli models. */
  user_lora_ids?: string[];
}

export interface EditMemoryPreview {
  model_id: string;
  device: string;
  plan: {
    max_dimension: number;
    required_ram: number;
    reserve_ram: number;
    gpu_budget: number;
    process_limit?: number;
    vae_tiling?: boolean;
    stream_text_encoder?: boolean;
    stream_dit_blocks?: boolean;
    use_flash_attention?: boolean;
    text_encoder: 'cpu' | 'gpu';
    vae: 'cpu' | 'gpu';
    offload: boolean;
    kandinsky_memory_plan?: string | null;
  } | null;
  automatic: boolean;
  reason: string;
  message: string;
  required_bytes: number;
  available_ram: number;
  available_gpu: number;
  missing_bytes: number;
  ceiling: number;
  smaller_size: number | null;
  sizes: number[];
}

export interface EditMemoryPreviewReply {
  device: string;
  busy: boolean;
  results: EditMemoryPreview[];
}

export function editPreviewChoice(
  results: readonly EditMemoryPreview[],
  preferredId: string,
): EditMemoryPreview | undefined {
  return preferredId
    ? results.find((entry) => entry.model_id === preferredId && entry.plan)
    : results.find((entry) => entry.automatic && entry.plan);
}

export function editPreviewFit(preview: EditMemoryPreview | null): Fit {
  return preview?.plan
    ? 'runs'
    : preview?.reason === 'unknown_memory' || !preview
      ? 'unknown'
      : 'too_heavy';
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
 * Whether the bundle runs on the CPU because no GPU here can edit (`cpu_fallback`, marked
 * `cpu_only` by the host on such a computer): FLUX.2 klein 4B, minutes per edit.
 */
export function editOnCpuRoute(
  model: Pick<EditModel, 'cpu_only' | 'cpu_fallback'> | undefined,
): boolean {
  return editRunsOnCpu(model) && Boolean(model?.cpu_fallback);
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
  expert?: Pick<EditExpertState, 'textEncoder' | 'vae' | 'vramLimitMb'>,
  addon?: EditModel,
  extraLoraBytes = 0,
): boolean {
  if (!device || (!editGpuDevice(device) && !editRunsOnCpu(model))) return false;
  const loraUnified = Math.floor(extraLoraBytes * LORA_UNIFIED_SHARE * 1.1);
  const peak = editPeakEstimate(model);
  if (editInHostMemory(model, device) && peak) {
    const total = capabilities.system_ram_total;
    const needed = peak + (editOnCpuRoute(model) ? extraLoraBytes : loraUnified);
    return total > 0 && needed + editReserve(total, false) <= total;
  }
  const primaryFits = editCapacity(capabilities, device, model) >= editRequirement(model, device);
  if (!primaryFits) return false;
  if (device.id === 'mps' && extraLoraBytes > 0 && capabilities.system_ram_total > 0) {
    const sys = editSystemMemoryNeededForSize(
      model,
      capabilities,
      device,
      512,
      expert,
      addon,
      false,
      extraLoraBytes,
    );
    return sys.totalNeeded <= capabilities.system_ram_total;
  }
  if (device.id !== 'mps' && capabilities.system_ram_total > 0 && model.files.length > 0) {
    const sys = editSystemMemoryNeededForSize(
      model,
      capabilities,
      device,
      512,
      expert,
      addon,
      false,
      extraLoraBytes,
    );
    return sys.totalNeeded <= capabilities.system_ram_total;
  }
  return true;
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
  expert?: Pick<EditExpertState, 'textEncoder' | 'vae' | 'vramLimitMb'>,
  addon?: EditModel,
  extraLoraBytes = 0,
): Fit {
  if (!device || !editCapacity(capabilities, device, model)) return 'unknown';
  if (!editModelFits(model, capabilities, device, expert, addon, extraLoraBytes)) {
    return 'too_heavy';
  }
  // On a Mac, and for a CPU-only bundle in system memory, the bundle's peak plus the engine's
  // reserve for other apps is what has to be free; above two thirds of the memory the edit
  // starts only when little else is open. On a discrete GPU, the same applies when CPU parts
  // (text encoder / VAE) use over two thirds of system memory.
  const hostMemory = editInHostMemory(model, device);
  const loraUnified = Math.floor(extraLoraBytes * LORA_UNIFIED_SHARE * 1.1);
  if (device.id === 'mps' || hostMemory) {
    const total = capabilities.system_ram_total;
    const peak =
      editPeakEstimate(model, quick) + (editOnCpuRoute(model) ? extraLoraBytes : loraUnified);
    if (peak + editReserve(total, !hostMemory) > total * HEAVY_SHARE) {
      return 'heavy';
    }
  } else if (capabilities.system_ram_total > 0 && model.files.length > 0) {
    const sys = editSystemMemoryNeededForSize(
      model,
      capabilities,
      device,
      512,
      expert,
      quick ? addon : undefined,
      false,
      extraLoraBytes,
    );
    if (sys.totalNeeded > capabilities.system_ram_total * HEAVY_SHARE) {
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
  if (editOnCpuRoute(model)) return editCpuRouteMemory(model, 512);
  return (quick ? model.peak_unified_quick_bytes : undefined) ?? model.peak_unified_bytes ?? 0;
}

/**
 * System memory an edit on the CPU route needs at `limit` px: the whole bundle, as sd-cli maps
 * it, and a quarter GiB for every 512 x 512 px area beyond the first
 * (`edit_memory.cpu_route_memory`, from the peaks measured with real weights).
 */
function editCpuRouteMemory(model: Pick<EditModel, 'files'>, limit: number): number {
  const mapped = model.files.reduce((sum, file) => sum + file.size_bytes, 0);
  const growth = Math.max(0, (limit / 512) ** 2 - 1);
  return mapped + Math.floor((EDIT_GIB / 4) * growth);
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

/**
 * The bundle a computer starts with. On a Mac: the preferred family's largest
 * bundle whose engine peak stays within 35% of unified memory, leaving the rest to macOS and
 * open apps. `quickFor` says whether a model's edits run Quick: the add-on's memory then counts
 * (with Quick, 16 GB → FLUX.2 klein Q4_0, 24–36 GB → FLUX.2 klein Q8_0, 48 GB → Qwen Q3_K_S,
 * 64 GB → Q6_K, 96 GB → Q8_0; with Best, 36 GB → Qwen Q3_K_S and 48 GB → Q4_K_M). Qwen at 2 bits
 * is left to an explicit choice: FLUX.2 klein Q8_0 is the faster default there.
 * A dedicated GPU, and a Mac where nothing fits the share, take the preferred
 * family's largest compatible bundle, if any. Workers with live admission supply their own order.
 */
export function recommendAnyEditModel(
  listed: EditModel[],
  capabilities: CapabilityInfo,
  device?: DeviceInfo,
  quickFor: (model: EditModel) => boolean = () => false,
): EditModel | undefined {
  // Keep speed add-ons, Labs, licensed opt-ins and alternatives such as Qwen Small
  // available for their explicit entry points.
  const models = available(listed).filter(
    (model) =>
      !model.kind &&
      !model.alternative_to &&
      !model.terms_acceptance_required &&
      model.support_tier !== 'labs',
  );
  if (device?.id === 'mps') {
    const budget = capabilities.system_ram_total * MAC_DEFAULT_EDIT_SHARE;
    for (const family of EDIT_FAMILIES) {
      const comfortable = models
        .filter(
          (model) =>
            model.family === family.id &&
            model.quantization !== 'Q2_K' &&
            editModelFits(model, capabilities, device) &&
            editPeakEstimate(model, quickFor(model)) <= budget,
        )
        .at(-1);
      if (comfortable) return comfortable;
    }
  }
  for (const family of EDIT_FAMILIES) {
    const fits = models.filter(
      (model) => model.family === family.id && editModelFits(model, capabilities, device),
    );
    // On the CPU route the smallest size edits fastest, as the engine prefers it.
    const fit = editOnCpuRoute(fits[0]) ? fits[0] : fits.at(-1);
    if (fit) return fit;
  }
  return undefined;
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
  return available(addons ?? []).find(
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
  allowOverMinimum: boolean;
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
  allowOverMinimum: false,
};

function validPlacement(value: string | undefined): EditPlacement {
  return value === 'gpu' || value === 'cpu' ? value : 'auto';
}

/** GPU memory choices for a discrete card: Automatic plus whole-GB bounds from 4 GB up. */
export function editVramOptions(device?: DeviceInfo, tr: Translator = translate): EditVramOption[] {
  const options: EditVramOption[] = [{ value: 0, label: tr('settings.general.previewPatch.auto') }];
  if (!device || device.id === 'mps') return options;
  const maxGb = Math.floor((device.total_memory + EDIT_GIB / 4) / EDIT_GIB);
  const totalMb = Math.floor(device.total_memory / EDIT_MIB);
  for (let gb = 4; gb <= maxGb; gb++) {
    options.push({
      value: Math.min(gb * 1024, totalMb),
      label: tr('edit.expert.upToGb', { gb: formatNumber(gb, { useGrouping: false }) }),
    });
  }
  return options;
}

/** The five expert values that apply to this engine, device and model. */
export function editExpert(
  settings: Pick<
    UiSettings,
    | 'edit_text_encoder'
    | 'edit_vae'
    | 'edit_vram_limit_mb'
    | 'edit_allow_any_size'
    | 'edit_allow_over_minimum'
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
    return { textEncoder, vae, vramLimitMb: 0, allowAnySize: false, allowOverMinimum: false };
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
    allowOverMinimum: Boolean(settings.edit_allow_over_minimum),
  };
}

/**
 * Whether `model` is above this discrete GPU's minimum (`too_heavy` by GPU size, not host
 * or unified memory) while the user has enabled trying edit models above their GPU's size.
 */
export function editModelOverMinimum(
  model: EditModel | undefined,
  capabilities: CapabilityInfo,
  device: DeviceInfo | undefined,
  expert: Pick<EditExpertState, 'allowOverMinimum'>,
): boolean {
  if (!model || !device || device.id === 'mps' || !expert.allowOverMinimum) return false;
  if (editInHostMemory(model, device) || !editCapacity(capabilities, device, model)) return false;
  return device.total_memory + EDIT_GIB / 4 < model.min_vram_gb * EDIT_GIB;
}

/** Human-readable phrases for each active expert override, in display order. */
export function editExpertChanges(expert: EditExpertState, tr: Translator = translate): string[] {
  const changes: string[] = [];
  if (expert.textEncoder !== 'auto') {
    changes.push(
      tr('edit.expert.textEncoderOn', { where: expert.textEncoder === 'cpu' ? 'CPU' : 'GPU' }),
    );
  }
  if (expert.vae !== 'auto') {
    changes.push(tr('edit.expert.vaeOn', { where: expert.vae === 'cpu' ? 'CPU' : 'GPU' }));
  }
  if (expert.vramLimitMb > 0) {
    changes.push(
      tr('edit.expert.vramUpToGb', {
        gb: formatNumber(Math.round(expert.vramLimitMb / 1024), { useGrouping: false }),
      }),
    );
  }
  if (expert.allowAnySize) {
    changes.push(tr('edit.expert.anyEditSize'));
  }
  if (expert.allowOverMinimum) {
    changes.push(tr('edit.expert.modelsLargerThanGpu'));
  }
  return changes;
}

/** `liveAvailableRam` of -1 says a job is running or waiting: the free memory then read is that
 *  job's footprint, not what the next one will find, so only the computer's total counts. */
export const FREE_MEMORY_UNKNOWN = -1;

export function editAvailableSystemRam(
  capabilities: Pick<CapabilityInfo, 'system_ram_available'>,
  liveAvailableRam = 0,
): number {
  if (liveAvailableRam < 0) return 0;
  return liveAvailableRam > 0 ? liveAvailableRam : capabilities.system_ram_available || 0;
}

function editDiscreteGpuBudget(
  device: DeviceInfo,
  expert?: Pick<EditExpertState, 'vramLimitMb'>,
): number {
  const total = device.total_memory;
  const free = device.free_memory || total;
  const reserve = Math.max(EDIT_GIB, Math.floor(total * 0.08));
  return expert && expert.vramLimitMb > 0
    ? expert.vramLimitMb * EDIT_MIB
    : Math.min(Math.floor(total * 0.9), free - reserve);
}

function discretePlacementsForSize(
  model: EditModel,
  device: DeviceInfo,
  limit: number,
  expert?: Pick<EditExpertState, 'textEncoder' | 'vae' | 'vramLimitMb'>,
  addon?: EditModel,
  extraLoraBytes = 0,
): { gpuFits: boolean; vaeOnCpu: boolean; textEncoderOnCpu: boolean } {
  const budget = editDiscreteGpuBudget(device, expert);
  if (model.runtime === 'kandinsky5_i2i') {
    const gpuFits =
      device.total_memory + EDIT_GIB / 4 >= model.min_vram_gb * EDIT_GIB &&
      budget >= Math.floor(11 * EDIT_GIB);
    return { gpuFits, vaeOnCpu: false, textEncoderOnCpu: false };
  }
  const diffusion =
    roleBytes(model.files, 'diffusion') +
    (addon?.files ?? []).reduce((sum, file) => sum + file.size_bytes, 0) +
    extraLoraBytes;
  const vae = roleBytes(model.files, 'vae');
  const encoders = roleBytes(model.files, 'text_encoder') + roleBytes(model.files, 'vision');
  const working = editActivationMemory(false, limit);
  const gpuFitsBase = diffusion + working <= budget;
  const vaeFits = diffusion + vae + working <= budget;
  const vaeOnCpu = expert?.vae === 'cpu' || (expert?.vae !== 'gpu' && !vaeFits);
  const vaeOnGpu = !vaeOnCpu;
  const teFits = diffusion + (vaeOnGpu ? vae : 0) + encoders + working <= budget;
  const textEncoderOnCpu =
    expert?.textEncoder === 'cpu' ||
    (expert?.textEncoder !== 'gpu' && !((expert?.vae === 'cpu' || vaeOnGpu) && teFits));
  // A part chosen for the GPU fits its own phase: the runtime stages weights in RAM and loads
  // each part for its phase (`edit_memory._choose_discrete_placement`, #194).
  const vaeStagedFits = vae + working <= budget;
  const teStagedFits = encoders + working <= budget;
  const gpuFits =
    device.total_memory + EDIT_GIB / 4 >= model.min_vram_gb * EDIT_GIB &&
    gpuFitsBase &&
    !(expert?.vae === 'gpu' && !vaeFits && !vaeStagedFits) &&
    !(expert?.textEncoder === 'gpu' && !teFits && !teStagedFits);
  return { gpuFits, vaeOnCpu, textEncoderOnCpu };
}

/**
 * System memory (in bytes) an edit needs at `limit` px (512, 768, or 1024), including the
 * engine's OS/apps reserve, when parts run on the CPU or in unified memory.
 *
 * Formula sources (`src/localsr/core/edit_memory.py` and `src/localsr/core/edit_catalog.json`):
 * - Working buffers (`activation_memory`):
 *   - Unified memory or CPU-only (`runs_on_cpu` / `_plan_on_host`): `1.5 GiB * (limit / 512)^2`
 *     (1.5 GiB at 512 px, 3.375 GiB at 768 px, 6.0 GiB at 1024 px).
 *   - Discrete GPU host side (`unified = False`): `1.0 GiB * (limit / 512)^2`
 *     (1.0 GiB at 512 px, 2.25 GiB at 768 px, 4.0 GiB at 1024 px).
 * - Phase peak (`estimate_edit_memory`): weights are memory-mapped and freed between phases, so
 *   host RAM holds `max(conditioning, sampling) * 1.1` (10% runtime overhead), where
 *   `conditioning = text_encoder + vision` when on CPU, and
 *   `sampling = (vae when on CPU) + working + (diffusion when in host RAM or offloaded above
 *   the GPU's minimum)`.
 * - Catalog 512 px peaks (`peak_unified_bytes` / `peak_unified_quick_bytes`, measured on M1 Pro
 *   for Q2_K/Small * 1.02 `MEASURED_MARGIN`, phase-model for others): for unified or CPU-only
 *   runs above 512 px, scales by `1.1 * (activations(limit) - activations(512))` when sampling
 *   is the limiting phase.
 * - Host reserve (`reserve_for`): `max(2 GiB, floor(total * 0.10))` on unified memory (macOS),
 *   `max(4 GiB, floor(total * 0.10))` on Windows/Linux (`unified = false`).
 */
export function editSystemMemoryNeededForSize(
  model: EditModel,
  capabilities: Pick<CapabilityInfo, 'system_ram_total'>,
  device: DeviceInfo | undefined,
  limit: number,
  expert?: Pick<EditExpertState, 'textEncoder' | 'vae' | 'vramLimitMb'>,
  addon?: EditModel,
  overMinimum?: boolean,
  extraLoraBytes = 0,
): { required: number; reserve: number; totalNeeded: number } {
  if (!device) return { required: 0, reserve: 0, totalNeeded: 0 };
  const totalRam = capabilities.system_ram_total;
  const hostMemory = editInHostMemory(model, device);
  const loraActive = model.runtime === 'kandinsky5_i2i' ? 0 : Math.max(0, extraLoraBytes);
  const loraUnifiedFootprint = Math.floor(loraActive * LORA_UNIFIED_SHARE);

  if (hostMemory && editOnCpuRoute(model)) {
    const reserve = editReserve(totalRam, false);
    const required = editCpuRouteMemory(model, limit) + loraActive;
    return { required, reserve, totalNeeded: required + reserve };
  }
  if (device.id === 'mps' || hostMemory) {
    const reserve = editReserve(totalRam, device.id === 'mps');
    const encoders = roleBytes(model.files, 'text_encoder') + roleBytes(model.files, 'vision');
    const diffusion = roleBytes(model.files, 'diffusion') + loraUnifiedFootprint;
    const vae = roleBytes(model.files, 'vae');
    const working = editActivationMemory(true, limit);
    const peak512 = editPeakEstimate(model, Boolean(addon));
    let required = 0;
    if (peak512 > 0 && model.files.length === 0) {
      const larger = Math.max(0, working - editActivationMemory(true, 512));
      required = Math.floor(peak512 + (larger + loraUnifiedFootprint) * 1.1);
    } else if (peak512 > 0) {
      const fileSampling512 = diffusion + vae + editActivationMemory(true, 512);
      if (encoders > fileSampling512) {
        required = Math.floor(Math.max(encoders, diffusion + vae + working) * 1.1);
      } else {
        const larger = Math.max(0, working - editActivationMemory(true, 512));
        required = Math.max(
          Math.floor(encoders * 1.1),
          Math.floor(peak512 + (larger + loraUnifiedFootprint) * 1.1),
        );
      }
    } else if (model.files.length > 0) {
      required = Math.floor(Math.max(encoders, diffusion + vae + working) * 1.1);
    } else {
      return { required: 0, reserve: 0, totalNeeded: 0 };
    }
    return { required, reserve, totalNeeded: required + reserve };
  }

  const reserve = editReserve(totalRam, false);
  if (model.runtime === 'kandinsky5_i2i') {
    // Two-phase pread streaming keeps host RAM <= 3.3 GiB beside a 16 GB discrete GPU.
    const required = Math.floor(3.3 * EDIT_GIB * 1.1);
    return { required, reserve, totalNeeded: required + reserve };
  }
  const diffusion = roleBytes(model.files, 'diffusion');
  const addonSize =
    (addon?.files ?? []).reduce((sum, file) => sum + file.size_bytes, 0) + loraActive;
  const vae = roleBytes(model.files, 'vae');
  const encoders = roleBytes(model.files, 'text_encoder') + roleBytes(model.files, 'vision');
  const working = editActivationMemory(false, limit);
  const isOverMin =
    overMinimum ?? device.total_memory + EDIT_GIB / 4 < model.min_vram_gb * EDIT_GIB;

  let required = 0;
  if (isOverMin) {
    // When the transformer exceeds the GPU's minimum, --offload-to-cpu places the text
    // encoder and VAE on the CPU and stages the transformer in host RAM.
    required = Math.floor(Math.max(encoders, diffusion + addonSize + vae + working) * 1.1);
  } else {
    const { vaeOnCpu, textEncoderOnCpu } = discretePlacementsForSize(
      model,
      device,
      limit,
      expert,
      addon,
      loraActive,
    );
    const conditioning = textEncoderOnCpu ? encoders : 0;
    const sampling = (vaeOnCpu ? vae : 0) + working;
    required = Math.floor(Math.max(conditioning, sampling) * 1.1);
  }
  return { required, reserve, totalNeeded: required + reserve };
}

function displayGbAbove(bytes: number, ceilingBytes = 0): number {
  const rounded = Math.round(bytes / EDIT_GIB);
  if (ceilingBytes > 0 && bytes > ceilingBytes && rounded * EDIT_GIB <= ceilingBytes) {
    return Math.max(rounded + 1, Math.ceil(bytes / EDIT_GIB));
  }
  return rounded;
}

export interface EditSystemMemoryState {
  neededBytes: number;
  neededGb: number;
  totalGb: number;
  availableBytes: number;
  availableGbText: string;
  exceedsTotal: boolean;
  exceedsAvailable: boolean;
  exceedsShare: boolean;
  minimumExceedsTotal: boolean;
}

export function editSystemMemoryState(
  model: EditModel,
  capabilities: Pick<CapabilityInfo, 'system_ram_total' | 'system_ram_available'>,
  device: DeviceInfo | undefined,
  limit: number,
  expert?: Pick<EditExpertState, 'textEncoder' | 'vae' | 'vramLimitMb' | 'allowOverMinimum'>,
  addon?: EditModel,
  liveAvailableRam = 0,
  extraLoraBytes = 0,
): EditSystemMemoryState {
  const totalRam = capabilities.system_ram_total;
  const availableBytes = editAvailableSystemRam(capabilities, liveAvailableRam);
  const { totalNeeded } = editSystemMemoryNeededForSize(
    model,
    capabilities,
    device,
    limit,
    expert,
    addon,
    undefined,
    extraLoraBytes,
  );
  const min512 =
    limit === 512
      ? totalNeeded
      : editSystemMemoryNeededForSize(
          model,
          capabilities,
          device,
          512,
          expert,
          addon,
          undefined,
          extraLoraBytes,
        ).totalNeeded;
  const exceedsTotal = totalRam > 0 && totalNeeded > 0 && totalNeeded > totalRam;
  const minimumExceedsTotal = totalRam > 0 && min512 > 0 && min512 > totalRam;
  const exceedsAvailable =
    availableBytes > 0 && totalNeeded > 0 && totalNeeded > availableBytes && !exceedsTotal;
  const exceedsShare =
    Boolean(device && editInHostMemory(model, device)) &&
    totalRam > 0 &&
    totalNeeded > totalRam * HEAVY_SHARE &&
    !exceedsTotal;
  const ceiling = exceedsTotal ? totalRam : exceedsAvailable ? availableBytes : 0;
  return {
    neededBytes: totalNeeded,
    neededGb: displayGbAbove(totalNeeded, ceiling),
    totalGb: Math.round(totalRam / EDIT_GIB),
    availableBytes,
    availableGbText: String(Math.floor(availableBytes / EDIT_GIB)),
    exceedsTotal,
    exceedsAvailable,
    exceedsShare,
    minimumExceedsTotal,
  };
}

export interface EditSizeAssessment {
  size: number;
  fits: boolean;
  gpuFits: boolean;
  reason: 'fits' | 'cannot_system' | 'may_not_fit_now' | 'needs_more_system' | 'needs_more_gpu';
  system: EditSystemMemoryState;
}

export function editSizeAssessment(
  model: EditModel | undefined,
  capabilities: Pick<CapabilityInfo, 'system_ram_total' | 'system_ram_available'>,
  device: DeviceInfo | undefined,
  size: number,
  expert: EditExpertState,
  addon?: EditModel,
  liveAvailableRam = 0,
  extraLoraBytes = 0,
): EditSizeAssessment {
  if (!model || !device) {
    return {
      size,
      fits: size === 512,
      gpuFits: true,
      reason: 'fits',
      system: {
        neededBytes: 0,
        neededGb: 0,
        totalGb: 0,
        availableBytes: 0,
        availableGbText: '0',
        exceedsTotal: false,
        exceedsAvailable: false,
        exceedsShare: false,
        minimumExceedsTotal: false,
      },
    };
  }
  const system = editSystemMemoryState(
    model,
    capabilities,
    device,
    size,
    expert,
    addon,
    liveAvailableRam,
    extraLoraBytes,
  );
  const gpuFits =
    device.id === 'mps' || editRunsOnCpu(model)
      ? true
      : discretePlacementsForSize(model, device, size, expert, addon, extraLoraBytes).gpuFits;
  if (system.exceedsTotal) {
    return { size, fits: false, gpuFits, reason: 'cannot_system', system };
  }
  if (system.exceedsAvailable) {
    return { size, fits: false, gpuFits, reason: 'may_not_fit_now', system };
  }
  if (system.exceedsShare) {
    return { size, fits: false, gpuFits, reason: 'needs_more_system', system };
  }
  if (!gpuFits) {
    return { size, fits: false, gpuFits, reason: 'needs_more_gpu', system };
  }
  return { size, fits: true, gpuFits, reason: 'fits', system };
}

/**
 * The longest edit edge recommended for this model, computer and expert settings,
 * matching the engine's size fit on discrete cards and Mac memory tiers on Apple Silicon,
 * and the computer's total system memory for CPU parts. Memory that is free right now only
 * adds a "may not fit right now" warning (`editSizeAssessment`): the reading is taken when
 * the engine starts, so it must not lock sizes, and the engine checks free memory itself
 * before an edit starts.
 */
export function editRecommendedSize(
  model: EditModel | undefined,
  capabilities: CapabilityInfo,
  device: DeviceInfo | undefined,
  expert: EditExpertState,
  addon?: EditModel,
  extraLoraBytes = 0,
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
  if (editInHostMemory(model, device)) {
    return editHostRecommendedSize(model, capabilities, device, addon, extraLoraBytes);
  }
  const totalRam = capabilities.system_ram_total;
  for (const candidate of [1024, 768] as const) {
    const { gpuFits } = discretePlacementsForSize(
      model,
      device,
      candidate,
      expert,
      addon,
      extraLoraBytes,
    );
    if (!gpuFits) continue;
    if (model.files.length > 0) {
      const { totalNeeded } = editSystemMemoryNeededForSize(
        model,
        capabilities,
        device,
        candidate,
        expert,
        addon,
        false,
        extraLoraBytes,
      );
      if (totalRam > 0 && totalNeeded > totalRam) continue;
    }
    return candidate;
  }
  return 512;
}

/**
 * The longest edit edge recommended for a CPU-only bundle held in system memory: the largest
 * size whose estimate (the 512 px peak plus the engine's larger working buffers) and the
 * host's reserve stay within two thirds of total memory and within available memory when reported.
 */
function editHostRecommendedSize(
  model: EditModel,
  capabilities: CapabilityInfo,
  device: DeviceInfo,
  addon?: EditModel,
  extraLoraBytes = 0,
): number {
  const total = capabilities.system_ram_total;
  // On the CPU route one edit at 512 px takes minutes: a larger size is chosen by hand.
  if (!total || editOnCpuRoute(model)) return 512;
  for (const candidate of [1024, 768] as const) {
    const { totalNeeded } = editSystemMemoryNeededForSize(
      model,
      capabilities,
      device,
      candidate,
      undefined,
      addon,
      undefined,
      extraLoraBytes,
    );
    if (!totalNeeded) return 512;
    if (totalNeeded <= total * HEAVY_SHARE) return candidate;
  }
  return 512;
}

/** The edit size shown in the panel and sent to the engine. */
export function editSizeFor(
  savedSize: number,
  recommendedSize: number,
  expert: Pick<EditExpertState, 'allowAnySize'>,
): number {
  if (!savedSize) return recommendedSize;
  return expert.allowAnySize ? savedSize : Math.min(savedSize, recommendedSize);
}

/** Output size of an edit: fit inside the limit, aligned to 32 pixels like the worker does. */
export function editDimensions(width: number, height: number, limit: number): [number, number] {
  const ratio = Math.min(1, limit / Math.max(1, width, height));
  const align = (value: number): number => Math.max(32, Math.floor((value * ratio) / 32) * 32);
  return [align(width), align(height)];
}

/**
 * The computer an edit or Reflections time is for, as the noun in `A rough estimate for {unit}.`
 * and `Measured in your own jobs on {unit}.`: `this Mac`, the graphics card's name, else
 * `this computer`. (`editHardwareLabel` is a clause: "this Mac has 16 GB of unified memory".)
 */
export function editTimeUnit(
  device?: DeviceInfo,
  model?: Pick<EditModel, 'cpu_only'>,
  tr: Translator = translate,
): string {
  if (device?.id === 'mps') return tr('modelLibrary.edit.hardware.thisMac');
  if (!device || device.id === 'cpu' || (model && editInHostMemory(model, device)))
    return tr('estimate.time.thisComputer');
  return device.name;
}

/** What this computer offers, for the sentence beside a bundle's requirement. */
export function editHardwareLabel(
  capabilities: CapabilityInfo,
  device?: DeviceInfo,
  model?: Pick<EditModel, 'cpu_only'>,
  where?: 'unified' | 'system' | 'gpu',
  tr: Translator = translate,
): string {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  if (!device) return tr('modelLibrary.edit.hardware.noGpu');
  if (where === 'system') {
    const sysGb = Math.round(capabilities.system_ram_total / EDIT_GIB);
    return tr('modelLibrary.edit.hardware.systemHas', { gb: fmtInt(sysGb) });
  }
  const gb = Math.round(editCapacity(capabilities, device, model) / EDIT_GIB);
  if (device.id === 'mps') return tr('modelLibrary.edit.hardware.macHas', { gb: fmtInt(gb) });
  return model && editInHostMemory(model, device)
    ? tr('modelLibrary.edit.hardware.systemHas', { gb: fmtInt(gb) })
    : tr('modelLibrary.edit.hardware.deviceHas', { device: device.name, gb: fmtInt(gb) });
}

/**
 * The memory a bundle needs on this computer and where it is: a Mac's `unified` memory, the
 * `system` memory of a computer that runs a CPU-only bundle, or a card's `gpu` memory.
 * `gb` is 0 for a Mac size nobody measured.
 */
export function editNeededMemory(
  model: EditModel,
  device?: DeviceInfo,
  capabilities?: Pick<CapabilityInfo, 'system_ram_total' | 'system_ram_available'>,
  expert?: Pick<EditExpertState, 'textEncoder' | 'vae' | 'vramLimitMb' | 'allowOverMinimum'>,
  addon?: EditModel,
): { gb: number; where: 'unified' | 'system' | 'gpu' } {
  if (device?.id === 'mps') return { gb: model.min_unified_memory_gb, where: 'unified' };
  if (editInHostMemory(model, device)) {
    return { gb: Math.round(editRequirement(model, device) / EDIT_GIB), where: 'system' };
  }
  if (device && capabilities && capabilities.system_ram_total > 0 && model.files.length > 0) {
    const gpuFits = device.total_memory + EDIT_GIB / 4 >= model.min_vram_gb * EDIT_GIB;
    const sys = editSystemMemoryState(model, capabilities, device, 512, expert, addon);
    if ((gpuFits || expert?.allowOverMinimum) && sys.exceedsTotal) {
      return { gb: sys.neededGb, where: 'system' };
    }
  }
  return { gb: model.min_vram_gb, where: 'gpu' };
}

export function editRuntimeLabel(
  device?: DeviceInfo,
  model?: Pick<EditModel, 'cpu_only' | 'runtime'>,
  tr: Translator = translate,
): string {
  if (model?.runtime === 'kandinsky5_i2i') {
    return device?.id === 'mps'
      ? tr('modelLibrary.edit.runtime.pytorchMetal')
      : tr('modelLibrary.edit.runtime.pytorchCudaRocm');
  }
  if (model && editRunsOnCpu(model)) return 'CPU';
  return device?.id === 'mps' ? 'Metal' : tr('modelLibrary.edit.runtime.cudaRocmVulkan');
}

export interface EditStartNote {
  text: string;
  chooseRuntime?: boolean;
}

/**
 * The single status note shown above Start for Edit, in priority order: first match wins.
 * Keeping the order in one list makes it straightforward to insert additional Edit notes.
 */
export function editStartNote(
  params: {
    blockReason: string;
    canChooseRuntime?: boolean;
    model: EditModel | undefined;
    capabilities: CapabilityInfo;
    device: DeviceInfo | undefined;
    expert: Pick<
      EditExpertState,
      'textEncoder' | 'vae' | 'vramLimitMb' | 'allowOverMinimum' | 'allowAnySize'
    >;
    overMinimum: boolean;
    sizeShown: number;
    recommendedSize?: number;
    sysState: EditSystemMemoryState | undefined;
  },
  tr: Translator = translate,
): EditStartNote | null {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  const {
    blockReason,
    canChooseRuntime,
    model,
    capabilities,
    device,
    expert,
    overMinimum,
    sizeShown,
    recommendedSize,
    sysState,
  } = params;
  const rules: { when: boolean; note: () => EditStartNote }[] = [
    {
      when: Boolean(blockReason),
      note: () => ({ text: blockReason, chooseRuntime: Boolean(canChooseRuntime) }),
    },
    {
      when: Boolean(sysState?.exceedsAvailable),
      note: () => ({
        text: tr('edit.memory.noteExceedsAvailable', {
          size: fmtInt(sizeShown),
          neededGb: fmtInt(sysState!.neededGb),
          availGb: sysState!.availableGbText,
        }),
      }),
    },
    {
      when: Boolean(sysState?.exceedsTotal || sysState?.exceedsShare),
      note: () => ({
        text: tr('edit.memory.noteExceedsTotal', {
          size: fmtInt(sizeShown),
          neededGb: fmtInt(sysState!.neededGb),
          totalGb: fmtInt(sysState!.totalGb),
        }),
      }),
    },
    {
      when: Boolean(overMinimum && model),
      note: () => {
        const need = editNeededMemory(model!, device, capabilities, expert);
        const cardGb = Math.round(editCapacity(capabilities, device, model) / EDIT_GIB);
        return {
          text: tr('edit.memory.noteOverMinimum', {
            neededGb: fmtInt(need.gb),
            cardGb: fmtInt(cardGb),
          }),
        };
      },
    },
    {
      when: Boolean(expert.allowAnySize && recommendedSize && sizeShown > recommendedSize),
      note: () => ({
        text: tr('edit.memory.noteAboveRecommended', {
          size: fmtInt(sizeShown),
          recommended: fmtInt(recommendedSize!),
        }),
      }),
    },
  ];
  return rules.find((rule) => rule.when)?.note() ?? null;
}

// Where a model's memory need is: a Mac's unified memory, system memory (CPU-only or CPU offload), a card's.
function editNeedsText(
  model: EditModel,
  device: DeviceInfo,
  capabilities: CapabilityInfo,
  expert: Pick<EditExpertState, 'textEncoder' | 'vae' | 'vramLimitMb' | 'allowOverMinimum'>,
  tr: Translator,
): string {
  const need = editNeededMemory(model, device, capabilities, expert);
  const gb = formatNumber(need.gb, { useGrouping: false });
  if (need.where === 'unified') return tr('edit.memory.needsUnified', { gb });
  return need.where === 'system'
    ? tr('edit.memory.needsSystem', { gb })
    : tr('edit.memory.needsGpu', { gb });
}

/** Block reason text when the chosen edit model exceeds this computer's memory. */
export function editBlockMemoryMessage(
  params: {
    model: EditModel;
    device: DeviceInfo;
    capabilities: CapabilityInfo;
    editModels: readonly EditModel[];
    expert: Pick<EditExpertState, 'textEncoder' | 'vae' | 'vramLimitMb' | 'allowOverMinimum'>;
    sysState?: EditSystemMemoryState;
  },
  tr: Translator = translate,
): string {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  const { model, device, capabilities, editModels, expert, sysState } = params;
  const pickLine = editModels.some((candidate) => editModelFits(candidate, capabilities, device))
    ? tr('edit.memory.chooseSmaller')
    : tr('edit.memory.noListedFits');
  if (sysState?.minimumExceedsTotal) {
    return tr('edit.memory.blockSystemRam', {
      model: model.name,
      neededGb: fmtInt(sysState.neededGb),
      totalGb: fmtInt(sysState.totalGb),
      pickLine,
    });
  }
  return tr('edit.memory.blockHardware', {
    model: model.name,
    needs: editNeedsText(model, device, capabilities, expert, tr),
    hardware: editHardwareLabel(capabilities, device, model, undefined, tr),
    pickLine,
  });
}

/** Whether a model id belongs to the edit catalog (models, speed add-ons, or step models). */
export function isEditModelId(
  modelId: string,
  edit: Pick<EditSetup, 'models' | 'addons' | 'step_models'>,
): boolean {
  return [...edit.models, ...(edit.addons ?? []), ...(edit.step_models ?? [])].some(
    (model) => model.model_id === modelId,
  );
}
