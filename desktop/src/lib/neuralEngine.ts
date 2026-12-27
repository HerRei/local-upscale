import { translate, type Translator } from './i18n';
import { fitFor, type Fit } from './plan';
import type { CapabilityInfo, CatalogModel, DeviceInfo, UiSettings } from './types';

/**
 * The Hardware entry for Apple's Neural Engine. The worker still runs on the
 * `mps` device: supported models go through Core ML, the rest stay on the GPU.
 */
export const NEURAL_ENGINE_ID = 'neural-engine';

// Catalog architectures that Core ML runs, mirroring COMPUTE_UNITS in
// src/localsr/core/coreml_units.py (tests/test_coreml_runtime.py and engineParity.test.ts
// check it). The engine reads the architecture from the checkpoint, where `ESRGAN` and
// `RealESRGAN` are one (`GATE_ARCH_ALIASES`, same file); the catalog uses both names.
const NEURAL_ENGINE_ARCHITECTURES = new Set([
  'SPAN',
  'ESRGAN',
  'RealESRGAN',
  'FBCNN',
  'PULSE',
  'RealPLKSR',
]);
const CORE_ML_GPU_ARCHITECTURES = new Set([] as string[]);

/**
 * A catalog model, or only its architecture (a caller without the catalog entry). The catalog
 * entry is what decides: its `core_ml_units` are the engine's own rule
 * (coreml_runtime.catalog_coreml_units, which load_model in src/localsr/core/inference.py uses):
 * per-checkpoint exceptions such as the face model, and no Core ML for a checkpoint that shares
 * the photo's group-norm statistics across tiles (the 1x RealPLKSR denoiser), whatever its
 * architecture. The architecture sets above are the fallback for entries without that field.
 */
export type RouteModel =
  | string
  | {
      architecture?: CatalogModel['architecture'];
      shared_tile_statistics?: boolean;
      core_ml_units?: string[];
    };

function architectureOf(model?: RouteModel): string | undefined {
  return typeof model === 'string' ? model : model?.architecture;
}

/** Whether Core ML runs this model, on the Neural Engine first or on the Apple GPU only. */
function coreMlUnit(model: RouteModel): 'Neural Engine' | 'Apple GPU' | undefined {
  if (typeof model !== 'string' && model.shared_tile_statistics) return undefined;
  if (typeof model !== 'string' && model.core_ml_units) {
    const [first] = model.core_ml_units;
    if (first === 'CPU_AND_NE') return 'Neural Engine';
    return first === undefined ? undefined : 'Apple GPU';
  }
  const architecture = architectureOf(model) ?? '';
  if (NEURAL_ENGINE_ARCHITECTURES.has(architecture)) return 'Neural Engine';
  if (CORE_ML_GPU_ARCHITECTURES.has(architecture)) return 'Apple GPU';
  return undefined;
}

// Default catalog architectures an NPU runs when the engine does not report `npu_architectures`,
// mirroring NPU_ARCHITECTURES in src/localsr/core/onnx_runtime.py (tests/test_onnx_runtime.py
// and engineParity.test.ts check it).
const NPU_ARCHITECTURES = new Set([
  'SPAN',
  'PULSE',
  'ESRGAN',
  'RealESRGAN',
  'FBCNN',
  'NAFNet',
  'WinkyNet',
]);

/** Whether a model runs on the detected NPU; a custom model (no architecture) may. */
function npuRuns(capabilities: CapabilityInfo, architecture?: string): boolean {
  if (architecture === undefined) return true;
  const listed = capabilities.npu_architectures;
  if (listed && listed.length > 0) {
    if (listed.includes(architecture)) return true;
    if (architecture === 'RealESRGAN' && listed.includes('ESRGAN')) return true;
    if (architecture === 'ESRGAN' && listed.includes('RealESRGAN')) return true;
    return false;
  }
  return NPU_ARCHITECTURES.has(architecture);
}

function isNpu(capabilities: CapabilityInfo, deviceId: string): boolean {
  return capabilities.devices.some((device) => device.id === deviceId && device.type === 'npu');
}

/** The accelerator a model can use on this computer, for the model library. */
export function acceleratorFor(
  capabilities: CapabilityInfo,
  model?: RouteModel,
): 'Neural Engine' | 'NPU' | undefined {
  const architecture = architectureOf(model);
  if (!model || !architecture) return undefined;
  if (neuralEngineAvailable(capabilities) && coreMlUnit(model) === 'Neural Engine')
    return 'Neural Engine';
  if (
    capabilities.devices.some((device) => device.type === 'npu') &&
    npuRuns(capabilities, architecture)
  )
    return 'NPU';
  return undefined;
}

/** Whether a model runs on the Neural Engine; a custom model (no architecture) may. */
export function neuralEngineRuns(model?: RouteModel): boolean {
  return (
    model === undefined ||
    architectureOf(model) === undefined ||
    coreMlUnit(model) === 'Neural Engine'
  );
}

export function neuralEngineAvailable(capabilities: CapabilityInfo): boolean {
  return capabilities.devices.some((device) => device.id === 'mps' && device.neural_engine);
}

/** Hardware entries for image and frame-by-frame video jobs. The Neural Engine is listed
 *  only for a model it runs; for the others the Apple GPU is the Apple entry. */
export function hardwareChoices(capabilities: CapabilityInfo, model?: RouteModel): DeviceInfo[] {
  // An NPU is listed only for a model it runs; the engine runs the others on the CPU.
  const devices = npuRuns(capabilities, architectureOf(model))
    ? capabilities.devices
    : capabilities.devices.filter((device) => device.type !== 'npu');
  const mps = devices.find((device) => device.id === 'mps');
  if (!mps?.neural_engine || !neuralEngineRuns(model)) return devices;
  return devices.flatMap((device) =>
    device === mps ? [{ ...mps, id: NEURAL_ENGINE_ID, name: 'Neural Engine' }, mps] : [device],
  );
}

/**
 * The settings the window shows and sends. Automatic follows the latest engine choice.
 * An explicitly saved device the engine does not list (an unplugged GPU) reads as the CPU,
 * which the host also starts with; the saved value stays in the snapshot.
 */
export function withListedDevice<T extends Pick<UiSettings, 'device_id' | 'automatic_device'>>(
  settings: T,
  capabilities: CapabilityInfo,
): T {
  const { devices } = capabilities;
  // The capability event can reach the window before the saved settings refresh.
  const choice = capabilities.device_choice?.device_id;
  if (settings.automatic_device && choice && devices.some((device) => device.id === choice))
    return choice === settings.device_id ? settings : { ...settings, device_id: choice };
  if (!devices.length || devices.some((device) => device.id === settings.device_id))
    return settings;
  return {
    ...settings,
    device_id: devices.some((device) => device.id === 'cpu') ? 'cpu' : devices[0].id,
  };
}

export function selectedHardware(
  settings: Pick<UiSettings, 'device_id' | 'neural_engine'> &
    Partial<Pick<UiSettings, 'speed_mode'>>,
  capabilities: CapabilityInfo,
  model?: RouteModel,
): string {
  if (isNpu(capabilities, settings.device_id) && !npuRuns(capabilities, architectureOf(model)))
    return 'cpu';
  // Finest keeps FP32 and never takes the Core ML route (core/speed_modes.py uses_neural_engine).
  return settings.device_id === 'mps' &&
    settings.neural_engine !== false &&
    settings.speed_mode !== 'finest' &&
    neuralEngineAvailable(capabilities) &&
    neuralEngineRuns(model)
    ? NEURAL_ENGINE_ID
    : settings.device_id;
}

export function hardwarePatch(value: string, model?: RouteModel): Partial<UiSettings> {
  if (value === NEURAL_ENGINE_ID) return { device_id: 'mps', neural_engine: true };
  // For a model the Neural Engine cannot run, the Apple GPU is the only Apple entry:
  // choosing it keeps the preference for the models that can.
  if (value === 'mps') {
    return neuralEngineRuns(model)
      ? { device_id: 'mps', neural_engine: false }
      : { device_id: 'mps' };
  }
  return { device_id: value };
}

/** Keep the resolved device for planning, with the automatic choice saved separately. */
export function hardwarePreferencePatch(
  value: string,
  automaticDevice: string | undefined,
  model?: RouteModel,
): Partial<UiSettings> {
  if (value === 'auto' && automaticDevice)
    return { device_id: automaticDevice, automatic_device: true };
  return {
    ...hardwarePatch(value, model),
    ...(automaticDevice ? { automatic_device: false } : {}),
  };
}

/** What the status bar names before a job: the unit the selected model will use. */
export function engineLabel(
  settings: Pick<UiSettings, 'device_id' | 'neural_engine'>,
  capabilities: CapabilityInfo,
  model: RouteModel | undefined,
  fallback: string,
): string {
  const architecture = architectureOf(model);
  if (isNpu(capabilities, settings.device_id) && !npuRuns(capabilities, architecture))
    return 'CPU · this model does not run on the NPU';
  if (architecture === 'DDColor' && /^(directml|openvino|qnn)(:|$)/.test(settings.device_id))
    return 'CPU · DDColor runs on the CPU';
  if (selectedHardware(settings, capabilities) !== NEURAL_ENGINE_ID) return fallback;
  if (!model || !architecture) return 'Neural Engine where supported';
  const unit = coreMlUnit(model);
  if (unit === 'Neural Engine') return 'Neural Engine';
  if (unit === 'Apple GPU') return 'Apple GPU (Core ML)';
  return 'Apple GPU (Metal) · this model is unsupported on the Neural Engine';
}

/**
 * The accelerator the selected hardware will use for this model: the Neural Engine or an
 * NPU only when the model can use it and the Hardware setting points at it. The library's
 * "Runs on" cell and its fit lines both read this, so they cannot disagree.
 */
export function runsOnAccelerator(
  settings: Pick<UiSettings, 'device_id' | 'neural_engine'>,
  capabilities: CapabilityInfo,
  model?: RouteModel,
): 'Neural Engine' | 'NPU' | undefined {
  const accelerator = acceleratorFor(capabilities, model);
  if (accelerator === 'Neural Engine')
    return selectedHardware(settings, capabilities, model) === NEURAL_ENGINE_ID
      ? accelerator
      : undefined;
  if (accelerator === 'NPU')
    return isNpu(capabilities, settings.device_id) ? accelerator : undefined;
  return undefined;
}

export interface FitLine {
  fit: Fit;
  text: string;
  /** The unit the model runs on, as the text names it: the device, or its accelerator. */
  unit: string;
  /** The memory of the device the model runs on, in bytes; 0 when it reports none. */
  total_memory: number;
}

function fitLabel(fit: Fit, tr: Translator): string {
  switch (fit) {
    case 'runs':
      return tr('modelLibrary.fit.runs');
    case 'heavy':
      return tr('modelLibrary.fit.heavy');
    case 'too_heavy':
      return tr('modelLibrary.fit.tooHeavy');
    default:
      return '';
  }
}

/** How a model fits the selected hardware, worded for the details pane and the list rows. */
export function fitLine(
  model: {
    architecture?: string;
    shared_tile_statistics?: boolean;
    core_ml_units?: string[];
    vram_estimate_mb: number;
  },
  settings: Pick<UiSettings, 'device_id' | 'neural_engine'>,
  capabilities: CapabilityInfo,
  device: DeviceInfo | undefined,
  tr: Translator = translate,
): FitLine | undefined {
  // An NPU or ONNX route that does not run this model leaves it to the CPU.
  const cpuFallback =
    device &&
    ((isNpu(capabilities, device.id) && !npuRuns(capabilities, model.architecture)) ||
      (model.architecture === 'DDColor' && /^(directml|openvino|qnn)(:|$)/.test(device.id)));
  const used = cpuFallback
    ? (capabilities.devices.find((entry) => entry.id === 'cpu') ?? device)
    : device;
  const fit = fitFor(model, used);
  if (fit === 'unknown' || !used) return undefined;
  const accelerator = runsOnAccelerator(settings, capabilities, model);
  const unit = accelerator ?? used.name;
  return { fit, text: `${fitLabel(fit, tr)} · ${unit}`, unit, total_memory: used.total_memory };
}

/** Name interpolation only when it runs on a different unit from the upscale. */
export function interpolationHardwareLabel(
  label: string,
  deviceId: string,
  interpolating: boolean,
): string {
  if (!interpolating) return label;
  // Mirrors torch_device_for in src/localsr/video_models/rife/engine.py.
  const kind = deviceId.split(':', 1)[0];
  if (label === 'Neural Engine' && kind === 'mps') return `${label} · interpolation on GPU`;
  if (['directml', 'openvino', 'qnn'].includes(kind) && !label.startsWith('CPU'))
    return `${label} · interpolation on CPU`;
  return label;
}

/** Name DDColor only when it runs on a different unit from the primary model. */
export function colourHardwareLabel(
  label: string,
  deviceId: string,
  hasColourFix: boolean,
): string {
  if (!hasColourFix) return label;
  const kind = deviceId.split(':', 1)[0];
  if (label === 'Neural Engine' && kind === 'mps') return `${label} · colour on GPU`;
  if (['directml', 'openvino', 'qnn'].includes(kind) && !label.startsWith('CPU'))
    return `${label} · colour on CPU`;
  return label;
}
