import fs from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import { mayBeUnstable, UNSTABLE_FIX_ARCHITECTURES } from './fixStages';
import { hardwareChoices, NEURAL_ENGINE_ID } from './neuralEngine';
import type { CapabilityInfo, CatalogModel, DeviceInfo } from './types';

/**
 * What the engine decides from a model's architecture, read from its source and applied to
 * every model of the shipped catalog, so the window cannot offer or warn differently.
 */
const ROOT = path.resolve(__dirname, '../../..');
const engineSource = (file: string) =>
  fs.readFileSync(path.join(ROOT, 'src/localsr/core', file), 'utf-8');
const catalog = JSON.parse(
  fs.readFileSync(path.join(ROOT, 'desktop/src-tauri/resources/model-catalog.json'), 'utf-8'),
).models as CatalogModel[];

/** The engine reads the architecture from the checkpoint, where the catalog's two names for a design are one. */
const aliases = Object.fromEntries(
  [
    ...(
      /^GATE_ARCH_ALIASES = \{([^}]*)\}/m.exec(engineSource('coreml_units.py'))?.[1] ?? ''
    ).matchAll(/"(\w+)": "(\w+)"/g),
  ].map((match) => [match[1], match[2]]),
);
const engineName = (model: CatalogModel) => aliases[model.architecture] ?? model.architecture;

describe('architectures the engine treats alike', () => {
  it('reads the same alias table the window needs', () => {
    expect(aliases).toEqual({ RealESRGAN: 'ESRGAN', RealPLKSR: 'PLKSR' });
  });

  it('marks as unstable every 1× fix model whose output the engine checks', () => {
    const checked = new Set(
      /architecture in \{([^}]*)\}/
        .exec(engineSource('inference.py'))![1]
        .split(',')
        .map((name) => name.trim().replace(/"/g, '').toLowerCase()),
    );
    expect([...UNSTABLE_FIX_ARCHITECTURES].map((name) => name.toLowerCase()).sort()).toEqual(
      [...checked].sort(),
    );
    const fixes = catalog.filter((model) => model.native_scale === 1);
    for (const model of fixes) {
      expect(mayBeUnstable(model), model.model_id).toBe(
        checked.has(model.architecture.toLowerCase()),
      );
    }
    // The two NAFNet fixes, the GoPro deblur and the SIDD noise model.
    expect(mayBeUnstable(catalog.find((model) => model.model_id === 'nafnet_sidd_width64')!)).toBe(
      true,
    );
    expect(mayBeUnstable(catalog.find((model) => model.model_id === 'nafnet_gopro_deblur')!)).toBe(
      true,
    );
    expect(mayBeUnstable(catalog.find((model) => model.model_id === 'fbcnn_color')!)).toBe(false);
  });

  const device = (id: string, type: string, extra: Partial<DeviceInfo> = {}) =>
    ({
      id,
      type,
      name: id,
      total_memory: 0,
      free_memory: 0,
      supports_fp16: true,
      is_integrated: true,
      recommended_tile_sizes: [256],
      ...extra,
    }) as DeviceInfo;
  const capabilities = {
    devices: [device('mps', 'mps', { neural_engine: true }), device('npu', 'npu')],
  } as CapabilityInfo;

  it('offers the Neural Engine for the models Core ML runs on it, as the engine lists them', () => {
    // COMPUTE_UNITS (by architecture) and COMPUTE_UNITS_BY_CHECKPOINT (by model id) alike,
    // from coreml_units.py, which coreml_runtime and inference import them from.
    const units = Object.fromEntries(
      [...engineSource('coreml_units.py').matchAll(/^ {4}"(\w+)": \((\w+),/gm)].map((match) => [
        match[1],
        match[2],
      ]),
    );
    expect(Object.keys(units).length).toBeGreaterThan(3);
    // load_model asks with the catalog's statistics flag: a model that shares the photo's
    // statistics across tiles gets no Core ML units.
    expect(engineSource('inference.py')).toMatch(
      /coreml_units_for_checkpoint\([\s\S]{0,200}?shared_tile_statistics=/,
    );
    for (const model of catalog) {
      const rule =
        !model.shared_tile_statistics &&
        (units[model.model_id] ?? units[engineName(model)]) === 'NEURAL_ENGINE';
      // The catalog's exported units, which the host's estimates and Benchmark read too.
      expect(model.core_ml_units?.[0] === 'CPU_AND_NE', model.model_id).toBe(rule);
      const offered = hardwareChoices(capabilities, model).some(
        (entry) => entry.id === NEURAL_ENGINE_ID,
      );
      expect(offered, model.model_id).toBe(rule);
      // A caller with only the architecture agrees, except for the per-checkpoint rules.
      if (!model.shared_tile_statistics && !(model.model_id in units)) {
        const byName = hardwareChoices(capabilities, model.architecture).some(
          (entry) => entry.id === NEURAL_ENGINE_ID,
        );
        expect(byName, model.model_id).toBe(rule);
      }
    }
    // Best illustration is an ESRGAN checkpoint.
    const hfa2k = catalog.find((model) => model.model_id === 'esrgan_hfa2k_x4')!;
    expect(
      hardwareChoices(capabilities, hfa2k.architecture).some(
        (entry) => entry.id === NEURAL_ENGINE_ID,
      ),
    ).toBe(true);
  });

  it('offers the NPU for the models the engine runs on it', () => {
    const listed = /NPU_ARCHITECTURES = frozenset\(\{([^}]*)\}\)/
      .exec(engineSource('onnx_runtime.py'))![1]
      .split(',')
      .map((name) => name.trim().replace(/"/g, ''))
      .filter(Boolean);
    for (const model of catalog) {
      const offered = hardwareChoices(capabilities, model.architecture).some(
        (entry) => entry.type === 'npu',
      );
      expect(offered, model.model_id).toBe(listed.includes(engineName(model)));
    }
  });
});
