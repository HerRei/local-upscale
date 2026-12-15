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
export function groupedHardware(devices: DeviceInfo[]): HardwareGroup[] {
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
  return groups;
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

const BASE_HARDWARE_TIP =
  'Processor that runs the model, where GPUs are much faster than the CPU. On a Mac, Neural Engine runs supported models like Quick, and your pick returns on the next model that supports it.';

const DEFAULT_NPU_NOTE =
  "The NPU runs SPAN, PULSE, Real-ESRGAN, FBCNN and NAFNet models; others run on the CPU. LocalSR compiles a model once for the NPU, which can take a minute, and checks once that its result matches the CPU's.";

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

/** Hardware HelpTip copy, with the Snapdragon sentence added on Windows on ARM. */
export function hardwareHelpText(
  capabilities: Pick<CapabilityInfo, 'devices'>,
  platform: FfmpegPlatform,
  build?: AppSnapshot['build'],
): string {
  return isWindowsArm(capabilities, platform, build)
    ? `${BASE_HARDWARE_TIP} On a Snapdragon PC the NPU runs supported models like Quick.`
    : BASE_HARDWARE_TIP;
}

/** Settings > Performance note under Hardware when an NPU is selected. */
export function npuNote(capabilities: Pick<CapabilityInfo, 'npu_architectures'>): string {
  const raw = capabilities.npu_architectures;
  if (!raw || raw.length === 0) return DEFAULT_NPU_NOTE;
  const names: string[] = [];
  for (const arch of raw) {
    const label = NPU_ARCH_DISPLAY_NAMES[arch] ?? arch;
    if (label && !names.includes(label)) names.push(label);
  }
  if (names.length === 0) return DEFAULT_NPU_NOTE;
  const list =
    names.length === 1
      ? names[0]
      : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
  return `The NPU runs ${list} models; others run on the CPU. LocalSR prepares a model once for the NPU, which can take a few minutes, and checks once that its result matches the CPU's.`;
}

/**
 * Note explaining why the automatic choice landed on the CPU although a GPU exists (L206).
 * Empty once the selected device differs from that automatic choice.
 */
export function cpuFasterNote(
  capabilities: Pick<CapabilityInfo, 'device_choice'>,
  deviceId: string,
): string {
  const choice = capabilities.device_choice;
  if (
    choice?.code !== 'cpu_faster' ||
    !choice.slower_name ||
    deviceId !== (choice.device_id || 'cpu')
  ) {
    return '';
  }
  return `LocalSR uses the CPU: it was faster than the ${cleanDeviceName(choice.slower_name)} in the speed check.`;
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
): HardwareHint | null {
  if (isWindowsArm(capabilities, platform, build)) return null;
  const gpu = capabilities.gpu_suggestion;
  if (gpu?.download === 'intel-driver')
    return {
      text: `Runs on the CPU. ${cleanDeviceName(gpu.name)} can run models once Intel's compute driver, the intel-opencl-icd package, is installed.`,
      downloads: false,
    };
  if (gpu)
    return {
      text: `Runs on the CPU. This computer has ${cleanDeviceName(gpu.name)}, which the ${gpu.download} download of LocalSR can use.`,
      downloads: true,
    };
  const npu = capabilities.npu_hint;
  if (npu) {
    if (platform === 'linux' && npu.distro?.toLowerCase() === 'fedora') {
      return {
        text: `Runs on the CPU. The NPU (${cleanDeviceName(npu.name)}) needs Intel's NPU compiler (libnpu_driver_compiler.so from Intel's linux-npu-driver release); Fedora's intel-npu-driver package does not include it.`,
        downloads: false,
      };
    }
    return {
      text: `Runs on the CPU. The NPU (${cleanDeviceName(npu.name)}) can run models once ${
        platform === 'windows'
          ? 'the current Intel NPU driver'
          : "the intel-driver-compiler-npu package from Intel's NPU driver"
      } is installed.`,
      downloads: false,
    };
  }
  return null;
}
