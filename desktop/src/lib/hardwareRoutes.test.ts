import { describe, expect, it } from 'vitest';
import { translate } from './i18n';
import {
  cleanDeviceName,
  cpuHint,
  deviceLabel,
  gpuFallbackNote,
  groupedHardware,
  hardwareHelpText,
  optionLabel,
  routeOf,
} from './hardwareRoutes';
import { demoSnapshot } from './demo';
import type { DeviceInfo } from './types';

function device(id: string, name: string, type = id.split(':')[0]): DeviceInfo {
  return {
    id,
    type,
    name,
    total_memory: 0,
    free_memory: 0,
    supports_fp16: false,
    is_integrated: true,
    recommended_tile_sizes: [64, 128],
  };
}

const cpu = device('cpu', 'CPU');
const dml = device('directml:0', 'Intel(R) UHD Graphics 620 (DirectML)');
// OpenVINO's own name for the same GPU carries "(iGPU)"; the DirectML adapter name does not.
const ov = device('openvino:8680', 'Intel(R) UHD Graphics 620 (iGPU) (OpenVINO)');
const npu = device('openvino:80d1', 'Intel(R) AI Boost (NPU)', 'npu');
const nvidia = device('directml:1', 'NVIDIA GeForce RTX 3060 (DirectML)');

describe('hardware routes', () => {
  it('reads the route from the worker label and cleans the adapter name', () => {
    expect(routeOf(dml)).toBe('DirectML');
    expect(routeOf(ov)).toBe('OpenVINO');
    expect(routeOf(npu)).toBeNull();
    expect(routeOf(cpu)).toBeNull();
    // The same names as display_name in hardware.py (tests/test_hardware.py).
    expect(cleanDeviceName('Intel(R) UHD Graphics 620')).toBe('Intel UHD Graphics 620');
    expect(cleanDeviceName(ov.name)).toBe('Intel UHD Graphics 620');
    expect(cleanDeviceName('Intel(R) Arc(TM) A770 Graphics (dGPU)')).toBe(
      'Intel Arc A770 Graphics',
    );
    expect(cleanDeviceName('Intel® Arc™ 140V GPU (16GB)')).toBe('Intel Arc 140V GPU (16GB)');
    expect(cleanDeviceName(npu.name)).toBe('Intel AI Boost (NPU)');
    expect(cleanDeviceName('Apple GPU (Metal)')).toBe('Apple GPU (Metal)');
  });

  it('names a device in running text as the engine does', () => {
    expect(deviceLabel(dml)).toBe('Intel UHD Graphics 620 (DirectML)');
    expect(deviceLabel(ov)).toBe('Intel UHD Graphics 620 (OpenVINO)');
    expect(deviceLabel(npu)).toBe('Intel AI Boost (NPU)');
    expect(deviceLabel(cpu)).toBe('CPU');
  });

  it('groups a GPU reachable two ways under its name and keeps both routes as options', () => {
    const groups = groupedHardware([cpu, dml, ov, npu, nvidia]);
    expect(groups.map((group) => group.name)).toEqual([
      'CPU',
      'Intel UHD Graphics 620',
      'Intel AI Boost (NPU)',
      'NVIDIA GeForce RTX 3060',
    ]);
    expect(groups[1].options).toEqual([
      { id: 'directml:0', label: 'Intel UHD Graphics 620 · DirectML' },
      { id: 'openvino:8680', label: 'Intel UHD Graphics 620 · OpenVINO' },
    ]);
    // One route: one option named like the device, no route tag.
    expect(groups[3].options).toEqual([{ id: 'directml:1', label: 'NVIDIA GeForce RTX 3060' }]);
    expect(optionLabel(groups, 'openvino:8680')).toBe('Intel UHD Graphics 620 · OpenVINO');
    expect(optionLabel(groups, 'cuda:0')).toBe('');
  });

  it('keeps two cards with one name apart and numbers them', () => {
    const twin = device('directml:2', 'NVIDIA GeForce RTX 3060 (DirectML)');
    const groups = groupedHardware([nvidia, twin]);
    expect(groups.map((group) => group.options)).toEqual([
      [{ id: 'directml:1', label: 'NVIDIA GeForce RTX 3060 (1)' }],
      [{ id: 'directml:2', label: 'NVIDIA GeForce RTX 3060 (2)' }],
    ]);
  });

  it('leaves the routes of two identical cards apart: nothing pairs them for certain', () => {
    // DirectML lists adapters by index and OpenVINO by UUID, so card A can come first in one
    // list and second in the other. Grouping by name and order would switch cards with the route.
    const a380 = (id: string, route: string, kind = '') =>
      device(id, `Intel(R) Arc(TM) A380 Graphics${kind} (${route})`);
    const twins = [
      a380('directml:3', 'DirectML'),
      a380('directml:4', 'DirectML'),
      a380('openvino:b', 'OpenVINO', ' (dGPU)'),
      a380('openvino:a', 'OpenVINO', ' (dGPU)'),
    ];
    const groups = groupedHardware(twins);
    expect(groups.every((group) => group.options.length === 1)).toBe(true);
    expect(groups.map((group) => group.options[0])).toEqual([
      { id: 'directml:3', label: 'Intel Arc A380 Graphics · DirectML (1)' },
      { id: 'directml:4', label: 'Intel Arc A380 Graphics · DirectML (2)' },
      { id: 'openvino:b', label: 'Intel Arc A380 Graphics · OpenVINO (1)' },
      { id: 'openvino:a', label: 'Intel Arc A380 Graphics · OpenVINO (2)' },
    ]);
    // One route seeing two cards and the other one: still not certain which one.
    expect(
      groupedHardware([twins[0], twins[1], twins[2]]).map((group) => group.options[0].label),
    ).toEqual([
      'Intel Arc A380 Graphics · DirectML (1)',
      'Intel Arc A380 Graphics · DirectML (2)',
      'Intel Arc A380 Graphics · OpenVINO',
    ]);
    // The menu shows a single entry by its label.
    expect(groups[0].name).toBe('Intel Arc A380 Graphics · DirectML (1)');
  });

  it('names what a CPU-only run could use, and links only to another LocalSR download', () => {
    const capabilities = demoSnapshot().capabilities;
    expect(cpuHint(capabilities, 'linux')).toBeNull();

    capabilities.gpu_suggestion = { name: 'an NVIDIA GPU', download: 'CUDA' };
    expect(cpuHint(capabilities, 'linux')).toEqual({
      text: 'Runs on the CPU. This computer has an NVIDIA GPU, which the CUDA download of LocalSR can use.',
      downloads: true,
    });
    capabilities.gpu_suggestion = { name: 'Intel(R) UHD Graphics 620', download: 'DirectML' };
    expect(cpuHint(capabilities, 'windows')?.text).toContain(
      'This computer has Intel UHD Graphics 620, which the DirectML download',
    );

    // R1-01: the download already running is never offered; the hint names what is missing.
    capabilities.gpu_suggestion = { name: 'an AMD GPU', download: 'ROCm', unusable: 'kfd' };
    expect(cpuHint(capabilities, 'linux')).toEqual({
      text: 'Runs on the CPU. LocalSR cannot reach an AMD GPU: it needs access to /dev/kfd. Add your user to the render and video groups, then log in again.',
      downloads: false,
    });
    capabilities.gpu_suggestion = { name: 'an NVIDIA GPU', download: 'CUDA', unusable: 'driver' };
    expect(cpuHint(capabilities, 'linux')).toEqual({
      text: 'Runs on the CPU. This computer has an NVIDIA GPU, but LocalSR could not start it: its driver may be too old, or CUDA may not support this card.',
      downloads: false,
    });
    // PA-02: ROCm has no code for the card (an RX 5700 XT), so no download is offered.
    capabilities.gpu_suggestion = {
      name: 'an AMD GPU',
      download: 'ROCm',
      unusable: 'arch',
      arch: 'gfx1010',
    };
    expect(cpuHint(capabilities, 'linux')).toEqual({
      text: "Runs on the CPU. LocalSR's ROCm engine has no code for an AMD GPU (gfx1010), so it cannot use this card.",
      downloads: false,
    });

    // Intel's compute driver is a system package: named, not linked.
    capabilities.gpu_suggestion = { name: 'Intel graphics', download: 'intel-driver' };
    expect(cpuHint(capabilities, 'linux')).toEqual({
      text: "Runs on the CPU. Intel graphics can run models once Intel's compute runtime is installed (intel-opencl-icd on Debian and Ubuntu, intel-compute-runtime on Fedora).",
      downloads: false,
    });

    // So is the NPU compiler, which depends on the system.
    capabilities.gpu_suggestion = null;
    capabilities.npu_hint = { name: 'Intel(R) AI Boost', missing: 'compiler' };
    expect(cpuHint(capabilities, 'linux')).toEqual({
      text: "Runs on the CPU. The NPU (Intel AI Boost) can run models once the intel-driver-compiler-npu package from Intel's NPU driver is installed.",
      downloads: false,
    });
    capabilities.npu_hint = { name: 'Intel(R) AI Boost', missing: 'compiler', distro: 'fedora' };
    expect(cpuHint(capabilities, 'linux')).toEqual({
      text: "Runs on the CPU. The NPU (Intel AI Boost) needs Intel's NPU compiler (libnpu_driver_compiler.so from Intel's linux-npu-driver release); Fedora's intel-npu-driver package does not include it.",
      downloads: false,
    });
    capabilities.npu_hint = { name: 'Intel(R) AI Boost', missing: 'compiler', distro: 'ubuntu' };
    expect(cpuHint(capabilities, 'linux')).toEqual({
      text: "Runs on the CPU. The NPU (Intel AI Boost) can run models once the intel-driver-compiler-npu package from Intel's NPU driver is installed.",
      downloads: false,
    });
    expect(cpuHint(capabilities, 'windows')?.text).toBe(
      'Runs on the CPU. The NPU (Intel AI Boost) can run models once the current Intel NPU driver is installed.',
    );
  });

  it('names no Neural Engine in the Intel Mac edition, and the Snapdragon NPU on Windows on ARM', () => {
    const cpuOnly = { devices: [cpu] };
    const intel = {
      arch: 'x64' as const,
      labs: true,
      emulated: false,
      edition: 'macos-intel' as const,
    };
    const appleSilicon = { arch: 'arm64' as const, labs: false, emulated: false };
    const arm = {
      arch: 'arm64' as const,
      labs: true,
      emulated: false,
      edition: 'windows-arm' as const,
    };
    expect(hardwareHelpText(cpuOnly, 'macos', intel)).toBe(
      'The processor that runs the model. The Intel Mac edition runs every model on the CPU.',
    );
    expect(hardwareHelpText(cpuOnly, 'macos', intel)).not.toContain('Neural Engine');
    expect(hardwareHelpText(cpuOnly, 'macos', appleSilicon)).toContain('Neural Engine');
    expect(hardwareHelpText(cpuOnly, 'windows', arm)).toContain('Snapdragon');

    // Dedicated GPUs and Apple silicon are usually faster, while older integrated graphics can be slower.
    for (const tip of [
      hardwareHelpText(cpuOnly, 'macos', appleSilicon),
      hardwareHelpText(cpuOnly, 'windows', arm),
    ]) {
      expect(tip).not.toContain('GPUs are much faster than the CPU');
      expect(tip).toMatch(/older integrated graphics can be slower/i);
    }
    const deTip = hardwareHelpText(cpuOnly, 'macos', appleSilicon, (k, p) => translate(k, p, 'de'));
    expect(deTip).not.toContain('GPUs sind deutlich schneller als die CPU');
    expect(deTip).toMatch(/ältere integrierte Grafik/i);
    const zhTip = hardwareHelpText(cpuOnly, 'macos', appleSilicon, (k, p) =>
      translate(k, p, 'zh-CN'),
    );
    expect(zhTip).not.toContain('GPU 通常比 CPU 快得多');
    expect(zhTip).toContain('较旧的集成显卡');
  });

  it('a QNN device is labelled without its route', () => {
    const qnn = device('qnn:0', 'Snapdragon X Elite NPU (QNN)', 'npu');
    const adreno = device('directml:0', 'Qualcomm Adreno X1-85 GPU (DirectML)', 'directml');
    expect(routeOf(qnn)).toBe('QNN');
    expect(cleanDeviceName(qnn.name)).toBe('Snapdragon X Elite NPU');
    const groups = groupedHardware([qnn, adreno, cpu]);
    expect(groups.map((group) => group.options)).toEqual([
      [{ id: 'qnn:0', label: 'Snapdragon X Elite NPU' }],
      [{ id: 'directml:0', label: 'Qualcomm Adreno X1-85 GPU' }],
      [{ id: 'cpu', label: 'CPU' }],
    ]);
    // A GPU reachable through two routes still pairs beside a QNN NPU.
    const mixed = groupedHardware([qnn, dml, ov, cpu]);
    expect(mixed[1].name).toBe('Intel UHD Graphics 620');
    expect(mixed[1].options).toEqual([
      { id: 'directml:0', label: 'Intel UHD Graphics 620 · DirectML' },
      { id: 'openvino:8680', label: 'Intel UHD Graphics 620 · OpenVINO' },
    ]);
    // Windows on ARM has no other download to point to: cpuHint returns null.
    const armCaps = demoSnapshot({ armQnn: true }).capabilities;
    armCaps.gpu_suggestion = { name: 'Qualcomm Adreno X1-85 GPU', download: 'DirectML' };
    expect(cpuHint(armCaps, 'windows')).toBeNull();
    const armNoQnn = demoSnapshot().capabilities;
    armNoQnn.gpu_suggestion = { name: 'Qualcomm Adreno X1-85 GPU', download: 'DirectML' };
    expect(cpuHint(armNoQnn, 'windows', { arch: 'arm64', labs: true, emulated: false })).toBeNull();
  });

  it('explains the missing libnpu_driver_compiler.so on Fedora regardless of distro casing', () => {
    const capabilities = demoSnapshot().capabilities;
    capabilities.gpu_suggestion = null;
    capabilities.npu_hint = { name: 'Intel(R) AI Boost', missing: 'compiler', distro: 'Fedora' };
    expect(cpuHint(capabilities, 'linux')).toEqual({
      text: "Runs on the CPU. The NPU (Intel AI Boost) needs Intel's NPU compiler (libnpu_driver_compiler.so from Intel's linux-npu-driver release); Fedora's intel-npu-driver package does not include it.",
      downloads: false,
    });
  });

  it('says where a lost Intel XPU route sends the work on Windows', () => {
    const fallback = {
      route: 'xpu',
      route_name: 'Intel XPU',
      device_name: 'Intel(R) UHD Graphics 620',
      fallback_device_id: 'directml:0',
      fallback_name: 'Intel UHD Graphics 620 (DirectML)',
    };
    expect(gpuFallbackNote({ gpu_fallback: { ...fallback, reason: 'unsupported' } })).toBe(
      'Intel XPU does not support this GPU (Intel UHD Graphics 620). Available alternative: Intel UHD Graphics 620 (DirectML).',
    );
    expect(gpuFallbackNote({ gpu_fallback: { ...fallback, reason: 'init_failed' } })).toBe(
      'Intel XPU could not start on Intel UHD Graphics 620. Available alternative: Intel UHD Graphics 620 (DirectML).',
    );
    expect(
      gpuFallbackNote({
        gpu_fallback: {
          ...fallback,
          reason: 'unsupported',
          fallback_device_id: 'cpu',
          fallback_name: 'CPU',
        },
      }),
    ).toBe(
      'Intel XPU does not support this GPU (Intel UHD Graphics 620). Available alternative: CPU.',
    );
    expect(gpuFallbackNote({ gpu_fallback: null })).toBe('');
    expect(gpuFallbackNote({})).toBe('');
  });

  it('explains why Apple Silicon on macOS 14 uses the CPU (#350)', () => {
    expect(
      gpuFallbackNote({
        gpu_fallback: {
          route: 'mps',
          route_name: 'Apple GPU (Metal)',
          reason: 'legacy_macos',
          device_name: 'Apple M2 Pro',
          fallback_device_id: 'cpu',
          fallback_name: 'CPU',
        },
      }),
    ).toBe(
      'Apple GPU and Neural Engine acceleration require macOS 15 or newer. LocalSR is using CPU on this Mac. Update macOS to enable GPU acceleration.',
    );
  });
});

describe('gpuFallbackNote in the Windows ROCm edition', () => {
  it('says why an AMD GPU runs through DirectML or the CPU', () => {
    expect(
      gpuFallbackNote({
        gpu_fallback: {
          route: 'rocm',
          route_name: 'AMD ROCm',
          reason: 'unsupported',
          device_name: 'AMD Radeon RX 5700 XT',
          fallback_device_id: 'directml:0',
          fallback_name: 'AMD Radeon RX 5700 XT (DirectML)',
          detail: 'no ROCm kernels for gfx1010',
        },
      }),
    ).toBe(
      'AMD ROCm does not support this GPU (AMD Radeon RX 5700 XT). Available alternative: AMD Radeon RX 5700 XT (DirectML).',
    );
    expect(
      gpuFallbackNote({
        gpu_fallback: {
          route: 'rocm',
          route_name: 'AMD ROCm',
          reason: 'init_failed',
          device_name: 'AMD Radeon RX 9070 XT',
          fallback_device_id: 'cpu',
          fallback_name: 'CPU',
          detail: 'HIP did not start',
        },
      }),
    ).toBe('AMD ROCm could not start on AMD Radeon RX 9070 XT. Available alternative: CPU.');
  });
});
