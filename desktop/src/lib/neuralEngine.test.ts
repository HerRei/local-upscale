import { describe, expect, it } from 'vitest';
import {
  NEURAL_ENGINE_ID,
  acceleratorFor,
  engineLabel,
  fitLine,
  hardwareChoices,
  hardwarePatch,
  hardwarePreferencePatch,
  runsOnAccelerator,
  selectedHardware,
  withListedDevice,
} from './neuralEngine';
import type { CapabilityInfo, DeviceInfo } from './types';
import { automaticHardwareDevice, groupedHardware } from './hardwareRoutes';
import { demoSnapshot } from './demo';

function device(id: string, extra: Partial<DeviceInfo> = {}): DeviceInfo {
  return {
    id,
    type: id,
    name: id === 'mps' ? 'Apple GPU (Metal)' : id.toUpperCase(),
    total_memory: 0,
    free_memory: 0,
    supports_fp16: true,
    is_integrated: true,
    recommended_tile_sizes: [256],
    ...extra,
  };
}

function capabilities(neuralEngine: boolean): CapabilityInfo {
  return {
    devices: [device('mps', { neural_engine: neuralEngine }), device('cpu')],
  } as CapabilityInfo;
}

describe('Neural Engine hardware entry', () => {
  it('is listed before the Apple GPU only where Core ML is available', () => {
    expect(hardwareChoices(capabilities(true)).map((entry) => entry.id)).toEqual([
      NEURAL_ENGINE_ID,
      'mps',
      'cpu',
    ]);
    expect(hardwareChoices(capabilities(false)).map((entry) => entry.id)).toEqual(['mps', 'cpu']);
  });

  it('is the selection for the Apple GPU unless the user chose the GPU', () => {
    expect(selectedHardware({ device_id: 'mps' }, capabilities(true))).toBe(NEURAL_ENGINE_ID);
    expect(selectedHardware({ device_id: 'mps', neural_engine: false }, capabilities(true))).toBe(
      'mps',
    );
    expect(selectedHardware({ device_id: 'mps' }, capabilities(false))).toBe('mps');
    expect(selectedHardware({ device_id: 'cpu' }, capabilities(true))).toBe('cpu');
  });

  it('is never the route in Finest, which keeps FP32 and skips the Neural Engine', () => {
    expect(selectedHardware({ device_id: 'mps', speed_mode: 'finest' }, capabilities(true))).toBe(
      'mps',
    );
    expect(selectedHardware({ device_id: 'mps', speed_mode: 'faster' }, capabilities(true))).toBe(
      NEURAL_ENGINE_ID,
    );
  });

  it('maps both Apple entries onto the mps device', () => {
    expect(hardwarePatch(NEURAL_ENGINE_ID)).toEqual({ device_id: 'mps', neural_engine: true });
    expect(hardwarePatch('mps')).toEqual({ device_id: 'mps', neural_engine: false });
    expect(hardwarePatch('cpu')).toEqual({ device_id: 'cpu' });
  });

  it('is not offered for a model it cannot run, and that keeps the preference', () => {
    const on = { device_id: 'mps', neural_engine: true };
    expect(hardwareChoices(capabilities(true), 'HAT').map((entry) => entry.id)).toEqual([
      'mps',
      'cpu',
    ]);
    expect(selectedHardware(on, capabilities(true), 'HAT')).toBe('mps');
    // Choosing the Apple GPU there must not switch the Neural Engine off for Quick.
    expect(hardwarePatch('mps', 'HAT')).toEqual({ device_id: 'mps' });
    expect(selectedHardware(on, capabilities(true), 'SPAN')).toBe(NEURAL_ENGINE_ID);
    expect(hardwareChoices(capabilities(true), 'SPAN')[0].id).toBe(NEURAL_ENGINE_ID);
  });

  it('names the unit the selected model will run on', () => {
    const on = { device_id: 'mps', neural_engine: true };
    const caps = capabilities(true);
    expect(engineLabel(on, caps, 'SPAN', 'Apple GPU (Metal)')).toBe('Neural Engine');
    expect(engineLabel(on, caps, 'RealPLKSR', 'Apple GPU (Metal)')).toBe('Neural Engine');
    expect(engineLabel(on, caps, 'HAT', 'Apple GPU (Metal)')).toBe(
      'Apple GPU (Metal) · this model is unsupported on the Neural Engine',
    );
    expect(engineLabel({ ...on, neural_engine: false }, caps, 'SPAN', 'Apple GPU (Metal)')).toBe(
      'Apple GPU (Metal)',
    );
  });
});

describe('RealPLKSR on the Neural Engine', () => {
  // Core ML takes every RealPLKSR checkpoint except the 1x denoiser, which shares the photo's
  // group-norm statistics across tiles and so runs on PyTorch (load_model in inference.py).
  const catalog = demoSnapshot().catalog.models;
  const plksr = catalog.filter((model) => model.architecture === 'RealPLKSR');
  const denoiser = plksr.find((model) => model.model_id === 'denoise_realplksr_1x')!;
  const upscalers = plksr.filter((model) => model !== denoiser);
  const on = { device_id: 'mps', neural_engine: true };
  const caps = {
    devices: [
      device('mps', { neural_engine: true, total_memory: 16 * 1024 ** 3 }),
      device('cpu', { name: 'CPU', total_memory: 16 * 1024 ** 3 }),
    ],
  } as CapabilityInfo;
  const mps = caps.devices[0];

  it('covers the denoiser and the x4 upscalers of the catalog', () => {
    expect(denoiser.shared_tile_statistics).toBe(true);
    expect(upscalers.map((model) => model.model_id).sort()).toEqual([
      'localsr_cgi_art_x4',
      'localsr_manga_x4',
      'realplksr_hfa2k_anime_x4',
      'realplksr_nomoswebphoto_x4',
    ]);
  });

  it('runs the x4 upscalers on the Neural Engine', () => {
    for (const model of upscalers) {
      expect(acceleratorFor(caps, model), model.model_id).toBe('Neural Engine');
      expect(runsOnAccelerator(on, caps, model), model.model_id).toBe('Neural Engine');
      expect(selectedHardware(on, caps, model), model.model_id).toBe(NEURAL_ENGINE_ID);
      expect(hardwareChoices(caps, model)[0].id, model.model_id).toBe(NEURAL_ENGINE_ID);
      expect(engineLabel(on, caps, model, 'Apple GPU (Metal)'), model.model_id).toBe(
        'Neural Engine',
      );
      // Two own checkpoints have no memory estimate yet, which leaves their fit line out.
      const sized = { ...model, vram_estimate_mb: 1024 };
      expect(fitLine(sized, on, caps, mps)?.unit, model.model_id).toBe('Neural Engine');
    }
  });

  it('keeps the 1x denoiser on the Apple GPU, where it runs', () => {
    expect(acceleratorFor(caps, denoiser)).toBeUndefined();
    expect(runsOnAccelerator(on, caps, denoiser)).toBeUndefined();
    expect(selectedHardware(on, caps, denoiser)).toBe('mps');
    expect(hardwareChoices(caps, denoiser).map((entry) => entry.id)).toEqual(['mps', 'cpu']);
    expect(hardwarePatch('mps', denoiser)).toEqual({ device_id: 'mps' });
    expect(engineLabel(on, caps, denoiser, 'Apple GPU (Metal)')).toBe(
      'Apple GPU (Metal) · this model is unsupported on the Neural Engine',
    );
    expect(denoiser.vram_estimate_mb).toBeGreaterThan(0);
    expect(fitLine(denoiser, on, caps, mps)?.unit).toBe('Apple GPU (Metal)');
  });
});

describe('the catalog names what Core ML runs', () => {
  // The catalog's core_ml_units come from the engine's rule (coreml_runtime.catalog_coreml_units).
  const catalog = demoSnapshot().catalog.models;
  const model = (id: string) => catalog.find((entry) => entry.model_id === id)!;
  const on = { device_id: 'mps', neural_engine: true };
  const caps = capabilities(true);

  it('shows the face model on the Neural Engine, where Core ML runs it', () => {
    const faces = model('localsr_faces_x1');
    expect(faces.architecture).toBe('NAFNet');
    expect(acceleratorFor(caps, faces)).toBe('Neural Engine');
    expect(runsOnAccelerator(on, caps, faces)).toBe('Neural Engine');
    // Other NAFNet checkpoints stay on PyTorch.
    expect(acceleratorFor(caps, model('nafnet_sidd_width64'))).toBeUndefined();
  });

  it('follows the catalog entry over the architecture', () => {
    const span = model('span_photo_x4');
    expect(acceleratorFor(caps, { ...span, core_ml_units: [] })).toBeUndefined();
    expect(acceleratorFor(caps, { ...model('hat_s_x4'), core_ml_units: ['CPU_AND_NE'] })).toBe(
      'Neural Engine',
    );
    expect(engineLabel(on, caps, { ...span, core_ml_units: ['CPU_AND_GPU'] }, 'GPU')).toBe(
      'Apple GPU (Core ML)',
    );
  });
});

it('distinguishes automatic hardware from explicitly choosing the same accelerator', () => {
  const machine = {
    devices: [device('directml:0'), device('cpu')],
    device_choice: { device_id: 'directml:0', code: 'picked' },
  } as CapabilityInfo;
  const automatic = automaticHardwareDevice(machine);
  expect(automatic).toBe('directml:0');
  expect(groupedHardware(machine.devices, 'Automatic')[0].options[0].id).toBe('auto');
  expect(hardwarePreferencePatch('auto', automatic)).toEqual({
    device_id: 'directml:0',
    automatic_device: true,
  });
  expect(hardwarePreferencePatch('directml:0', automatic)).toEqual({
    device_id: 'directml:0',
    automatic_device: false,
  });
  expect(automaticHardwareDevice(capabilities(true))).toBeUndefined();
});

function npuMachine(): CapabilityInfo {
  return {
    devices: [
      device('openvino:gpu1', { type: 'openvino', name: 'Intel(R) Graphics (OpenVINO)' }),
      device('openvino:npu1', { type: 'npu', name: 'Intel(R) AI Boost (NPU)' }),
      device('cpu'),
    ],
  } as CapabilityInfo;
}

describe('Intel NPU hardware entry', () => {
  it('is offered only for models it runs', () => {
    expect(hardwareChoices(npuMachine(), 'SPAN').map((entry) => entry.id)).toEqual([
      'openvino:gpu1',
      'openvino:npu1',
      'cpu',
    ]);
    expect(hardwareChoices(npuMachine(), 'HAT').map((entry) => entry.id)).toEqual([
      'openvino:gpu1',
      'cpu',
    ]);
  });

  it('shows the CPU for a model it cannot run, which is where that model runs', () => {
    expect(selectedHardware({ device_id: 'openvino:npu1' }, npuMachine(), 'HAT')).toBe('cpu');
    expect(selectedHardware({ device_id: 'openvino:npu1' }, npuMachine(), 'SPAN')).toBe(
      'openvino:npu1',
    );
    expect(
      engineLabel({ device_id: 'openvino:npu1' }, npuMachine(), 'SPAN', 'Intel(R) AI Boost (NPU)'),
    ).toBe('Intel(R) AI Boost (NPU)');
    expect(
      engineLabel({ device_id: 'openvino:npu1' }, npuMachine(), 'HAT', 'Intel(R) AI Boost (NPU)'),
    ).toBe('CPU · this model does not run on the NPU');
  });

  it('names, for the model library, the accelerator a model can use on this computer', () => {
    expect(acceleratorFor(npuMachine(), 'SPAN')).toBe('NPU');
    expect(acceleratorFor(npuMachine(), 'RealESRGAN')).toBe('NPU');
    expect(acceleratorFor(npuMachine(), 'HAT')).toBeUndefined();
    expect(acceleratorFor(capabilities(true), 'FBCNN')).toBe('Neural Engine');
    expect(acceleratorFor(capabilities(false), 'SPAN')).toBeUndefined();
    expect(acceleratorFor(npuMachine(), undefined)).toBeUndefined();
  });

  it('a model the Snapdragon NPU does not take runs on the CPU and the pick returns', () => {
    const snapdragon: CapabilityInfo = {
      devices: [
        device('qnn:0', { type: 'npu', name: 'Snapdragon X Elite NPU (QNN)' }),
        device('directml:0', { type: 'directml', name: 'Qualcomm Adreno X1-85 GPU (DirectML)' }),
        device('cpu'),
      ],
      npu_architectures: ['SPAN', 'ESRGAN', 'NAFNet'],
    } as CapabilityInfo;

    expect(hardwareChoices(snapdragon, 'SPAN').map((entry) => entry.id)).toEqual([
      'qnn:0',
      'directml:0',
      'cpu',
    ]);
    expect(hardwareChoices(snapdragon, 'RealESRGAN').map((entry) => entry.id)).toEqual([
      'qnn:0',
      'directml:0',
      'cpu',
    ]);
    expect(hardwareChoices(snapdragon, 'HAT').map((entry) => entry.id)).toEqual([
      'directml:0',
      'cpu',
    ]);
    expect(hardwareChoices(snapdragon, 'FBCNN').map((entry) => entry.id)).toEqual([
      'directml:0',
      'cpu',
    ]);

    const picked = { device_id: 'qnn:0' };
    expect(selectedHardware(picked, snapdragon, 'HAT')).toBe('cpu');
    expect(selectedHardware(picked, snapdragon, 'FBCNN')).toBe('cpu');
    expect(selectedHardware(picked, snapdragon, 'SPAN')).toBe('qnn:0');
    expect(selectedHardware(picked, snapdragon, 'RealESRGAN')).toBe('qnn:0');
    expect(acceleratorFor(snapdragon, 'SPAN')).toBe('NPU');
    expect(acceleratorFor(snapdragon, 'RealESRGAN')).toBe('NPU');
    expect(acceleratorFor(snapdragon, 'FBCNN')).toBeUndefined();
    expect(acceleratorFor(snapdragon, 'HAT')).toBeUndefined();
  });
});

describe('withListedDevice', () => {
  const listed = (...ids: string[]) =>
    ({ devices: ids.map((id) => device(id)) }) as unknown as CapabilityInfo;

  it('keeps a device the engine lists, and any device before it has listed any', () => {
    const settings = { device_id: 'cuda:0' };
    expect(withListedDevice(settings, listed('cuda:0', 'cpu'))).toBe(settings);
    expect(withListedDevice(settings, listed())).toBe(settings);
  });

  it('reads an unlisted device as the CPU without changing the saved settings', () => {
    const settings = { device_id: 'cuda:7' };
    expect(withListedDevice(settings, listed('mps', 'cpu')).device_id).toBe('cpu');
    expect(settings.device_id).toBe('cuda:7');
  });

  it('follows a new engine choice in Automatic during the settings refresh', () => {
    const settings = { device_id: 'directml:0', automatic_device: true };
    const cuda: CapabilityInfo = {
      ...listed('cuda:0', 'cpu'),
      device_choice: { device_id: 'cuda:0', code: 'picked' },
    };
    expect(withListedDevice(settings, cuda).device_id).toBe('cuda:0');
    const reordered: CapabilityInfo = {
      ...listed('directml:0', 'directml:1', 'cpu'),
      device_choice: { device_id: 'directml:1', code: 'picked' },
    };
    expect(withListedDevice(settings, reordered).device_id).toBe('directml:1');
    expect(
      withListedDevice(settings, {
        ...reordered,
        device_choice: { device_id: 'cpu', code: 'cpu_faster' },
      }).device_id,
    ).toBe('cpu');
    expect(withListedDevice({ ...settings, automatic_device: false }, cuda).device_id).toBe('cpu');
    expect(settings.device_id).toBe('directml:0');
  });

  it('falls back to the first listed device when the CPU is not listed', () => {
    expect(withListedDevice({ device_id: 'cuda:7' }, listed('mps')).device_id).toBe('mps');
  });
});

describe('library fit line', () => {
  const GIB = 1024 ** 3;
  const mac = {
    devices: [
      device('mps', { neural_engine: true, total_memory: 16 * GIB }),
      device('cpu', { name: 'CPU', total_memory: 16 * GIB }),
    ],
  } as CapabilityInfo;
  const pc = {
    devices: [
      device('openvino:1', { type: 'npu', name: 'Intel AI Boost (NPU)', total_memory: 16 * GIB }),
      device('cpu', { name: 'CPU', total_memory: 16 * GIB }),
    ],
  } as CapabilityInfo;
  const span = { architecture: 'SPAN', vram_estimate_mb: 1024 };
  const hat = { architecture: 'HAT', vram_estimate_mb: 1024 };
  const find = (capabilities: CapabilityInfo, id: string) =>
    capabilities.devices.find((entry) => entry.id === id);
  const onMps = { device_id: 'mps', neural_engine: true };

  it('names the Neural Engine when the model and the selected hardware use it', () => {
    expect(fitLine(span, onMps, mac, find(mac, 'mps'))?.text).toBe(
      'Runs well here · Neural Engine',
    );
    expect(runsOnAccelerator(onMps, mac, 'SPAN')).toBe('Neural Engine');
  });

  it('names the device when the user chose the Apple GPU or the CPU', () => {
    const gpu = { device_id: 'mps', neural_engine: false };
    expect(fitLine(span, gpu, mac, find(mac, 'mps'))?.text).toBe(
      'Runs well here · Apple GPU (Metal)',
    );
    const cpu = { device_id: 'cpu', neural_engine: true };
    expect(fitLine(span, cpu, mac, find(mac, 'cpu'))?.text).toBe('Runs well here · CPU');
    expect(runsOnAccelerator(cpu, mac, 'SPAN')).toBeUndefined();
  });

  it('names the device for a model the accelerator cannot run', () => {
    expect(fitLine(hat, onMps, mac, find(mac, 'mps'))?.text).toBe(
      'Runs well here · Apple GPU (Metal)',
    );
    expect(runsOnAccelerator(onMps, mac, 'HAT')).toBeUndefined();
  });

  it('names an NPU only while it is selected, and the CPU for a model it does not run', () => {
    const npu = { device_id: 'openvino:1', neural_engine: true };
    expect(fitLine(span, npu, pc, find(pc, 'openvino:1'))?.text).toBe('Runs well here · NPU');
    expect(fitLine(hat, npu, pc, find(pc, 'openvino:1'))?.text).toBe('Runs well here · CPU');
    const cpu = { device_id: 'cpu', neural_engine: true };
    expect(fitLine(span, cpu, pc, find(pc, 'cpu'))?.text).toBe('Runs well here · CPU');
  });

  it('keeps the memory wording for tight and too heavy models', () => {
    const tight = { architecture: 'SPAN', vram_estimate_mb: 12 * 1024 };
    const huge = { architecture: 'SPAN', vram_estimate_mb: 20 * 1024 };
    expect(fitLine(tight, onMps, mac, find(mac, 'mps'))).toEqual({
      fit: 'heavy',
      text: 'Heavy here · Safe memory mode helps · Neural Engine',
      unit: 'Neural Engine',
      total_memory: 16 * GIB,
    });
    expect(fitLine(huge, onMps, mac, find(mac, 'mps'))).toEqual({
      fit: 'too_heavy',
      text: 'Too heavy for this device · Neural Engine',
      unit: 'Neural Engine',
      total_memory: 16 * GIB,
    });
  });

  it('names the unit the model runs on and the memory of that device, for a time and a total', () => {
    // A model an NPU cannot run goes to the CPU: the unit and the total are the CPU's.
    const npu = { device_id: 'openvino:1', neural_engine: true };
    const line = fitLine(
      { architecture: 'HAT', vram_estimate_mb: 1024 },
      npu,
      pc,
      find(pc, 'openvino:1'),
    );
    expect(line?.unit).toBe('CPU');
    expect(line?.total_memory).toBe(16 * GIB);
    expect(fitLine(span, onMps, mac, find(mac, 'mps'))?.unit).toBe('Neural Engine');
  });

  it('shows nothing when the memory is unknown', () => {
    expect(fitLine({ ...span, vram_estimate_mb: 0 }, onMps, mac, find(mac, 'mps'))).toBeUndefined();
  });
});

describe('interpolation hardware label', () => {
  it('names only a different unit when interpolation is enabled', async () => {
    const { interpolationHardwareLabel } = await import('./neuralEngine');
    expect(interpolationHardwareLabel('Neural Engine', 'mps', true)).toBe(
      'Neural Engine · interpolation on GPU',
    );
    expect(interpolationHardwareLabel('Apple GPU (Metal)', 'mps', true)).toBe('Apple GPU (Metal)');
    expect(interpolationHardwareLabel('Neural Engine', 'mps', false)).toBe('Neural Engine');
    expect(interpolationHardwareLabel('GPU (DirectML)', 'directml:0', true)).toBe(
      'GPU (DirectML) · interpolation on CPU',
    );
    expect(interpolationHardwareLabel('CPU · unsupported', 'qnn:0', true)).toBe(
      'CPU · unsupported',
    );
  });

  it('shows CPU or Apple GPU route notes for DDColor on unsupported accelerators', async () => {
    const { colourHardwareLabel } = await import('./neuralEngine');
    const directmlCaps = {
      devices: [
        device('directml:0', { type: 'directml', name: 'AMD Radeon (DirectML)' }),
        device('cpu'),
      ],
    } as CapabilityInfo;
    expect(
      engineLabel({ device_id: 'directml:0' }, directmlCaps, 'DDColor', 'AMD Radeon (DirectML)'),
    ).toBe('CPU · DDColor runs on the CPU');
    expect(colourHardwareLabel('Neural Engine', 'mps', true)).toBe('Neural Engine · colour on GPU');
    expect(colourHardwareLabel('AMD Radeon (DirectML)', 'directml:0', true)).toBe(
      'AMD Radeon (DirectML) · colour on CPU',
    );
    expect(colourHardwareLabel('AMD Radeon (DirectML)', 'directml:0', false)).toBe(
      'AMD Radeon (DirectML)',
    );
  });
});
