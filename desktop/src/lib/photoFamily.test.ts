import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import { familyOf, recommendedSizeForFamily, type FamilyContext } from './families';
import {
  PHOTO_BUNDLE_FEATURE,
  STEPPE_FEATURE,
  isExtraVariant,
  photoModelUnavailable,
} from './photoBundles';
import type { CapabilityInfo, DeviceInfo } from './types';

const GIB = 1024 ** 3;
const snapshot = demoSnapshot();
const photo = snapshot.catalog.photo_models!;
const engine = { features: [PHOTO_BUNDLE_FEATURE, STEPPE_FEATURE] };

function gpu(type: string, gib: number): DeviceInfo {
  return {
    id: `${type}:0`,
    type,
    name: type,
    total_memory: gib * GIB,
    free_memory: gib * GIB,
  } as DeviceInfo;
}

function sizes(type: string, gib: number, installed: string[] = []): string[] {
  const device = gpu(type, gib);
  const capabilities = { system_ram_total: 32 * GIB, devices: [device] } as Pick<
    CapabilityInfo,
    'devices' | 'system_ram_total'
  >;
  const photoUnavailable = Object.fromEntries(
    photo.map((model) => [
      model.model_id,
      photoModelUnavailable(
        { ...model, installed: installed.includes(model.model_id) },
        engine,
        capabilities,
        device.id,
      ),
    ]),
  );
  const context = {
    onMac: false,
    reflections: [],
    videoUnavailable: {},
    photoUnavailable,
  } as unknown as FamilyContext;
  const withInstalled = {
    ...snapshot,
    catalog: {
      ...snapshot.catalog,
      photo_models: photo.map((model) => ({
        ...model,
        installed: installed.includes(model.model_id),
      })),
    },
  };
  return familyOf('kandinsky_imagesr_2_q8', withInstalled, context).map((line) => line.model_id);
}

describe('Kandinsky ImageSR sizes by device', () => {
  it('marks only the INT8 file as an extra variant', () => {
    expect(photo.filter(isExtraVariant).map((model) => model.model_id)).toEqual([
      'kandinsky_imagesr_2_int8',
    ]);
  });

  it('lists two sizes where INT8 cannot run', () => {
    expect(sizes('cuda', 24)).toEqual(['kandinsky_imagesr_2_q8', 'kandinsky_imagesr_2_bf16']);
    expect(sizes('mps', 48)).toEqual(['kandinsky_imagesr_2_q8', 'kandinsky_imagesr_2_bf16']);
  });

  it('puts INT8 last on AMD graphics cards, after Q8 and BF16', () => {
    expect(sizes('rocm', 16)).toEqual([
      'kandinsky_imagesr_2_q8',
      'kandinsky_imagesr_2_bf16',
      'kandinsky_imagesr_2_int8',
    ]);
  });

  it('keeps an installed INT8 listed on a device that cannot run it', () => {
    expect(sizes('cuda', 24, ['kandinsky_imagesr_2_int8'])).toContain('kandinsky_imagesr_2_int8');
  });
});

describe('Steppe 2.1 Recursive family sizes and recommendations', () => {
  it('groups 20M, 100M, and 500M with short tags and shared AyVAE missing bytes', () => {
    const mac8: DeviceInfo = {
      id: 'mps',
      type: 'mps',
      name: 'Apple GPU (Metal)',
      total_memory: Math.round(5.33 * GIB),
      free_memory: Math.round(4.7 * GIB),
    } as DeviceInfo;
    const caps8 = { system_ram_total: 8 * GIB, devices: [mac8] } as Pick<
      CapabilityInfo,
      'devices' | 'system_ram_total'
    >;
    const snap = structuredClone(snapshot);
    snap.capabilities = { ...snap.capabilities, ...caps8 };
    const m20 = snap.catalog.photo_models!.find((m) => m.model_id === 'steppe_2_1_recursive_20m')!;
    m20.installed = true;
    const photoUnavailable = Object.fromEntries(
      snap.catalog.photo_models!.map((model) => [
        model.model_id,
        photoModelUnavailable(model, engine, caps8, 'mps'),
      ]),
    );
    const context = {
      onMac: true,
      reflections: [],
      videoUnavailable: {},
      photoUnavailable,
    } as unknown as FamilyContext;

    const lines = familyOf('steppe_2_1_recursive_20m', snap, context);
    expect(lines.map((line) => line.tag)).toEqual(['20M', '100M', '500M']);
    expect(lines.map((line) => line.fit)).toEqual(['runs', 'runs', 'too_heavy']);

    // Installing 20M marks ayvae_2d.safetensors present, so 100M only needs its 205 MB transformer.
    const m100Line = lines.find((line) => line.model_id === 'steppe_2_1_recursive_100m')!;
    expect(m100Line.missingBytes).toBe(205_144_008);

    // On an 8 GB Mac, Quick recommends 20M and Best recommends 100M (500M is blocked).
    expect(recommendedSizeForFamily(lines, snap, { quality: 'quick', device: mac8 })).toBe(
      'steppe_2_1_recursive_20m',
    );
    expect(recommendedSizeForFamily(lines, snap, { quality: 'best', device: mac8 })).toBe(
      'steppe_2_1_recursive_100m',
    );

    // On a 16 GB GPU, Best recommends 500M while Quick stays on 20M.
    const gpu16 = gpu('cuda', 16);
    const snap16 = structuredClone(snapshot);
    snap16.capabilities = {
      ...snap16.capabilities,
      system_ram_total: 16 * GIB,
      devices: [gpu16],
    };
    const lines16 = familyOf('steppe_2_1_recursive_20m', snap16, {
      onMac: false,
      reflections: [],
      videoUnavailable: {},
      photoUnavailable: {},
    } as unknown as FamilyContext);
    expect(recommendedSizeForFamily(lines16, snap16, { quality: 'quick', device: gpu16 })).toBe(
      'steppe_2_1_recursive_20m',
    );
    expect(recommendedSizeForFamily(lines16, snap16, { quality: 'best', device: gpu16 })).toBe(
      'steppe_2_1_recursive_500m',
    );
  });
});
