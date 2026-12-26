import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import { familyOf, type FamilyContext } from './families';
import { PHOTO_BUNDLE_FEATURE, isExtraVariant, photoModelUnavailable } from './photoBundles';
import type { CapabilityInfo, DeviceInfo } from './types';

const GIB = 1024 ** 3;
const snapshot = demoSnapshot();
const photo = snapshot.catalog.photo_models!;
const engine = { features: [PHOTO_BUNDLE_FEATURE] };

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
