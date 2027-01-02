import { formatList, translate, type Translator } from './i18n';
import { isIntelMacEdition } from './buildEdition';
import type { AppSnapshot, CapabilityInfo, DeviceInfo } from './types';
import type { FfmpegPlatform } from './platform';

/** How ONNX Runtime reaches a GPU or NPU; the worker names it in the device label (hardware.py). */
export type GpuRoute = 'DirectML' | 'OpenVINO' | 'QNN';

const ROUTE_SUFFIX = /\s*\((DirectML|OpenVINO|QNN)\)\s*$/;
// OpenVINO's own name for a GPU ends in "(iGPU)" or "(dGPU)"; the DirectML adapter name
// of the same GPU does not. Mirrors display_name in src/localsr/core/hardware.py.
const OPENVINO_KIND = /\s*\((iGPU|dGPU)\)\s*$/;

export function routeOf(device: Pick<DeviceInfo, 'name'>): GpuRoute | null {
  const match = ROUTE_SUFFIX.exec(device.name);
  return match ? (match[1] as GpuRoute) : null;
}

/** The adapter name as people know it: no trademark marks, no route tag. */
export function cleanDeviceName(name: string): string {
  return name
    .replace(ROUTE_SUFFIX, '')
    .replace(OPENVINO_KIND, '')
    .replace(/\((R|TM|C)\)|[®™©]/g, '')
    .replace(/\s{2,}/g, ' ')
    .trim();
}

/** A device in running text: the clean name, and the route in brackets as the engine says it. */
export function deviceLabel(device: Pick<DeviceInfo, 'name'>): string {
  const route = routeOf(device);
  const name = cleanDeviceName(device.name);
  return route ? `${name} (${route})` : name;
}

export interface HardwareOption {
  id: string;
  label: string;
}

export interface HardwareGroup {
  /** The GPU's name over its routes, or a single entry's own label. */
  name: string;
  /** One option per route of a paired GPU; anything else is a single option. */
  options: HardwareOption[];
}

/**
 * One group per physical device where that is certain. A GPU that ONNX Runtime reaches through
 * both DirectML and OpenVINO becomes one group with an option per route; the option still names
 * the GPU, so the closed menu says which GPU and which route.
 *
 * The device list carries no shared adapter identity (DirectML ids are adapter indices,
 * OpenVINO ids UUIDs, and the two lists can order identical cards differently), so the routes
 * are paired only when each route sees exactly one GPU of that name. Otherwise every route of
 * every card is its own entry, named with its route and numbered within it.
 */
export function groupedHardware(devices: DeviceInfo[], automaticLabel?: string): HardwareGroup[] {
  const entries = devices.map((device) => ({
    id: device.id,
    route: routeOf(device),
    name: cleanDeviceName(device.name),
  }));
  const count = (name: string, route: GpuRoute | null) =>
    entries.filter((entry) => entry.name === name && entry.route === route).length;
  const paired = (name: string) => count(name, 'DirectML') === 1 && count(name, 'OpenVINO') === 1;
  const groups: HardwareGroup[] = [];
  const pairs = new Map<string, HardwareGroup>();
  const numbers = new Map<string, number>();
  for (const entry of entries) {
    if (entry.route && paired(entry.name)) {
      let group = pairs.get(entry.name);
      if (!group) {
        group = { name: entry.name, options: [] };
        pairs.set(entry.name, group);
        groups.push(group);
      }
      group.options.push({ id: entry.id, label: `${entry.name} · ${entry.route}` });
      continue;
    }
    // On its own, an entry names its route when the same GPU also shows up through the other.
    const otherRoute = entries.some(
      (other) => other.name === entry.name && other.route && other.route !== entry.route,
    );
    let label = entry.route && otherRoute ? `${entry.name} · ${entry.route}` : entry.name;
    // Two cards with one name are numbered, so the closed menu tells them apart.
    if (count(entry.name, entry.route) > 1) {
      const number = (numbers.get(label) ?? 0) + 1;
      numbers.set(label, number);
      label = `${label} (${number})`;
    }
    groups.push({ name: label, options: [{ id: entry.id, label }] });
  }
  return automaticLabel
    ? [{ name: automaticLabel, options: [{ id: 'auto', label: automaticLabel }] }, ...groups]
    : groups;
}

/** The default that can use the per-model ONNX checks when the user leaves hardware automatic. */
export function automaticHardwareDevice(capabilities: CapabilityInfo): string | undefined {
  if (
    !capabilities.devices.some((device) => /^(directml|openvino|qnn|cuda|xpu)(:|$)/.test(device.id))
  )
    return undefined;
  const id = capabilities.device_choice?.device_id;
  return capabilities.devices.some((device) => device.id === id) ? id : undefined;
}

/** The label of the option with this id, for the closed menu's tooltip. */
export function optionLabel(groups: HardwareGroup[], id: string): string {
  for (const group of groups) {
    const option = group.options.find((entry) => entry.id === id);
    if (option) return option.label;
  }
  return '';
}

export interface HardwareHint {
  text: string;
  /** The fix is another download of LocalSR, so the hint links to the download page. */
  downloads: boolean;
}

const NPU_ARCH_DISPLAY_NAMES: Record<string, string> = {
  ESRGAN: 'Real-ESRGAN',
  RealESRGAN: 'Real-ESRGAN',
  PLKSR: 'RealPLKSR',
};

/** Whether this build or capability report is Windows on ARM (Snapdragon). */
export function isWindowsArm(
  capabilities: Pick<CapabilityInfo, 'devices'>,
  platform: FfmpegPlatform,
  build?: AppSnapshot['build'],
): boolean {
  return (
    (platform === 'windows' && build?.arch === 'arm64') ||
    capabilities.devices.some((device) => device.id.startsWith('qnn:'))
  );
}

/** Hardware HelpTip copy: the Snapdragon sentence on Windows on ARM, and no Neural Engine
 * sentence in the Intel Mac edition, which runs every model on the CPU. */
export function hardwareHelpText(
  capabilities: Pick<CapabilityInfo, 'devices'>,
  platform: FfmpegPlatform,
  build?: AppSnapshot['build'],
  tr: Translator = translate,
): string {
  if (isIntelMacEdition(build)) return tr('settings.performance.hardware.tipIntelMac');
  return isWindowsArm(capabilities, platform, build)
    ? tr('settings.performance.hardware.tipArm')
    : tr('settings.performance.hardware.tip');
}

/** Settings > Performance note under Hardware when an NPU is selected. */
export function npuNote(
  capabilities: Pick<CapabilityInfo, 'npu_architectures'>,
  tr: Translator = translate,
): string {
  const raw = capabilities.npu_architectures;
  if (!raw || raw.length === 0) return tr('settings.performance.hardware.npuDefaultNote');
  const names: string[] = [];
  for (const arch of raw) {
    const label = NPU_ARCH_DISPLAY_NAMES[arch] ?? arch;
    if (label && !names.includes(label)) names.push(label);
  }
  if (names.length === 0) return tr('settings.performance.hardware.npuDefaultNote');
  const models = formatList(names);
  return tr('settings.performance.hardware.npuDynamicNote', { models });
}

/**
 * Note explaining why the automatic choice landed on the CPU although a GPU exists (L206).
 * Empty once the selected device differs from that automatic choice.
 */
export function cpuFasterNote(
  capabilities: Pick<CapabilityInfo, 'device_choice'>,
  deviceId: string,
  tr: Translator = translate,
): string {
  const choice = capabilities.device_choice;
  if (
    choice?.code !== 'cpu_faster' ||
    !choice.slower_name ||
    deviceId !== (choice.device_id || 'cpu')
  ) {
    return '';
  }
  return tr('settings.performance.hardware.cpuFasterNote', {
    device: cleanDeviceName(choice.slower_name),
  });
}

/**
 * The note under Hardware when this edition's own GPU route (Windows Intel XPU or AMD ROCm)
 * cannot run on this computer and Automatic uses DirectML on the same GPU (or the CPU)
 * instead. A crash of the route during a job is the Automatic skip note instead
 * (`autoSkippedCrashedNote`). Empty when the route still serves another GPU.
 */
export function gpuFallbackNote(
  capabilities: Pick<CapabilityInfo, 'gpu_fallback'>,
  tr: Translator = translate,
): string {
  const fallback = capabilities.gpu_fallback;
  if (!fallback) return '';
  const values = {
    route: fallback.route_name,
    device: cleanDeviceName(fallback.device_name),
    fallback: fallback.fallback_name,
  };
  if (fallback.reason === 'legacy_macos') {
    return tr('settings.performance.hardware.gpuFallbackLegacyMacosNote', values);
  }
  if (fallback.reason === 'init_failed') {
    return tr('settings.performance.hardware.gpuFallbackStartNote', values);
  }
  return tr('settings.performance.hardware.gpuFallbackNote', values);
}

export interface SkippedCrashedDevice {
  deviceId: string;
  name: string;
  recorded: string;
  family?: string;
}

const SKIP_FAMILY_ALIASES: Record<string, string> = {
  realesrgan: 'ESRGAN',
  realplksr: 'PLKSR',
};

/**
 * The device Auto skipped because it crashed last time, when Automatic is active.
 */
export function skippedCrashedDevice(
  capabilities: Pick<CapabilityInfo, 'device_choice'>,
  automaticDevice: boolean,
  family?: string,
): SkippedCrashedDevice | null {
  if (!automaticDevice) return null;
  const choice = capabilities.device_choice;
  if (!choice) return null;
  if (choice.skipped_device_id && choice.skipped_name) {
    return {
      deviceId: choice.skipped_device_id,
      name: choice.skipped_name,
      recorded: choice.skipped_recorded ?? '',
    };
  }
  if (family && choice.family_skips) {
    const cleaned = family.trim();
    const canonical = SKIP_FAMILY_ALIASES[cleaned.toLowerCase()] ?? cleaned;
    const match = Object.entries(choice.family_skips).find(
      ([key]) => key.toLowerCase() === canonical.toLowerCase(),
    );
    if (match) {
      const [fam, entry] = match;
      return {
        deviceId: entry.skipped_device_id,
        name: entry.skipped_name,
        recorded: entry.skipped_recorded ?? '',
        family: fam,
      };
    }
  }
  return null;
}

/**
 * Plain explanation shown once when Automatic moved away from a device that crashed last time.
 */
export function autoSkippedCrashedNote(
  capabilities: Pick<CapabilityInfo, 'device_choice'>,
  automaticDevice: boolean,
  tr: Translator = translate,
  family?: string,
): string {
  const skipped = skippedCrashedDevice(capabilities, automaticDevice, family);
  if (!skipped) return '';
  return tr('settings.performance.hardware.autoSkippedCrashedNote', {
    device: skipped.name,
  });
}

/**
 * What a computer that runs on the CPU could use instead: another download of LocalSR, Intel's
 * compute driver, or the NPU compiler. The last two are system packages, so the hint names
 * them instead of linking to LocalSR's downloads. Windows on ARM has no other download to point to.
 */
export function cpuHint(
  capabilities: CapabilityInfo,
  platform: FfmpegPlatform,
  build?: AppSnapshot['build'],
  tr: Translator = translate,
): HardwareHint | null {
  if (isWindowsArm(capabilities, platform, build)) return null;
  const gpu = capabilities.gpu_suggestion;
  if (gpu) {
    const name = cleanDeviceName(gpu.name);
    const device =
      name === 'an AMD GPU'
        ? tr('hardware.cpuHint.amdGpu')
        : name === 'an NVIDIA GPU'
          ? tr('hardware.cpuHint.nvidiaGpu')
          : name === 'Intel graphics'
            ? tr('hardware.cpuHint.intelGraphics')
            : name;
    // R1-01: the download the GPU needs is the one running, so the hint names what keeps it away.
    // PA-02: ROCm has no code for this card, so no download helps.
    if (gpu.unusable === 'arch')
      return {
        text: tr('hardware.cpuHint.rocmUnsupported', { device, arch: gpu.arch ?? '' }),
        downloads: false,
      };
    if (gpu.unusable === 'kfd')
      return { text: tr('hardware.cpuHint.rocmNoAccess', { device }), downloads: false };
    if (gpu.unusable)
      return {
        text: tr('hardware.cpuHint.gpuNotStarted', { device, download: gpu.download }),
        downloads: false,
      };
    return gpu.download === 'intel-driver'
      ? { text: tr('hardware.cpuHint.intelDriver', { device }), downloads: false }
      : {
          text: tr('hardware.cpuHint.download', { device, download: gpu.download }),
          downloads: true,
        };
  }
  const npu = capabilities.npu_hint;
  if (npu) {
    const device = cleanDeviceName(npu.name);
    const key =
      platform === 'linux' && npu.distro?.toLowerCase() === 'fedora'
        ? 'hardware.cpuHint.fedoraNpu'
        : platform === 'windows'
          ? 'hardware.cpuHint.windowsNpu'
          : 'hardware.cpuHint.linuxNpu';
    return { text: tr(key, { device }), downloads: false };
  }
  return null;
}
