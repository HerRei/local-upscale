import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import {
  dereflectChosen,
  dereflectDefault,
  dereflectDownload,
  dereflectMissing,
  dereflectFit,
  dereflectModels,
  dereflectNeed,
  dereflectNeeds,
  dereflectSizeFit,
  dereflectSizeName,
  dereflectStage,
  dereflectTech,
} from './dereflect';
import { EDIT_GIB } from './editing';
import type { CapabilityInfo, DeviceInfo, EditModel } from './types';

const snapshot = demoSnapshot();
const sizes = (installed: string[] = []): EditModel[] =>
  dereflectModels({
    step_models: snapshot.edit.step_models!.map((model) => ({
      ...model,
      installed: installed.includes(model.model_id),
    })),
  });

/** A card of `gb` GiB the way drivers report it: a little under the nominal size. */
const card = (gb: number): { capabilities: CapabilityInfo; device: DeviceInfo } => {
  const device: DeviceInfo = {
    ...snapshot.capabilities.devices[0],
    id: 'cuda:0',
    type: 'cuda',
    total_memory: gb * EDIT_GIB - 32 * 1024 ** 2,
  };
  return { capabilities: { ...snapshot.capabilities, devices: [device] }, device };
};
const mac = (gb: number): { capabilities: CapabilityInfo; device: DeviceInfo } => {
  const device: DeviceInfo = {
    ...snapshot.capabilities.devices[0],
    id: 'mps',
    type: 'mps',
    total_memory: gb * EDIT_GIB,
  };
  return {
    capabilities: { ...snapshot.capabilities, system_ram_total: gb * EDIT_GIB, devices: [device] },
    device,
  };
};
const defaultOn = (
  where: { capabilities: CapabilityInfo; device: DeviceInfo | undefined },
  installed: string[] = [],
) => dereflectDefault(sizes(installed), where.capabilities, where.device)?.model_id;

describe('reflections, the sizes', () => {
  it('lists the three sizes, smallest first, and none on an older host', () => {
    expect(sizes().map((model) => model.model_id)).toEqual([
      'windowseat_q2',
      'windowseat_q3',
      'windowseat_q4',
    ]);
    expect(dereflectModels({})).toEqual([]);
    expect(dereflectModels({ step_models: [] })).toEqual([]);
  });

  it('names them Small, Medium and Large with their Q', () => {
    const all = sizes();
    expect(all.map((model) => dereflectSizeName(model, all))).toEqual(['Small', 'Medium', 'Large']);
    expect(all.map(dereflectTech)).toEqual(['Q2', 'Q3', 'Q4']);
  });

  it('prints the download as the app prints every size', () => {
    expect(sizes().map(dereflectDownload)).toEqual(['7.9 GB', '10.2 GB', '13.5 GB']);
  });

  it('stores the model and nothing else, and reads it back', () => {
    const all = sizes();
    expect(dereflectStage(all[1])).toEqual({ step: 'dereflect', model_id: 'windowseat_q3' });
    expect(dereflectChosen(all, dereflectStage(all[1]))).toBe(all[1]);
    expect(dereflectChosen(all, { step: 'dereflect', model_id: 'gone' })).toBeUndefined();
    expect(dereflectChosen(all, { step: 'dereflect' })).toBeUndefined();
    expect(dereflectChosen(all, undefined)).toBeUndefined();
  });
});

describe('reflections, the size a tick stores', () => {
  it('is Medium on a 16 GB card, Large stays a choice', () => {
    expect(defaultOn(card(16))).toBe('windowseat_q3');
  });

  it('is the largest size already downloaded that fits', () => {
    expect(defaultOn(card(16), ['windowseat_q2'])).toBe('windowseat_q2');
    expect(defaultOn(card(16), ['windowseat_q2', 'windowseat_q3'])).toBe('windowseat_q3');
    expect(defaultOn(card(16), ['windowseat_q4'])).toBe('windowseat_q4');
    // Installed but too heavy: it is not taken.
    expect(defaultOn(card(12), ['windowseat_q4'])).toBe('windowseat_q3');
  });

  it('follows the memory: Medium at 12 GB, Small at 8 GB, none at 6 GB or without a device', () => {
    expect(defaultOn(card(12))).toBe('windowseat_q3');
    expect(defaultOn(card(8))).toBe('windowseat_q2');
    expect(defaultOn(card(6))).toBeUndefined();
    expect(defaultOn({ capabilities: snapshot.capabilities, device: undefined })).toBeUndefined();
  });

  it('counts a card without a memory reading as able', () => {
    const none = card(16);
    none.device.total_memory = 0;
    expect(defaultOn(none)).toBe('windowseat_q3');
    expect(dereflectFit(sizes(), none.capabilities, none.device)).toBe('some');
  });

  it('on a Mac offers Small and Medium from 16 GB and never Large', () => {
    expect(defaultOn(mac(16))).toBe('windowseat_q3');
    expect(defaultOn(mac(24))).toBe('windowseat_q3');
    expect(defaultOn(mac(64))).toBe('windowseat_q3');
    const big = mac(64);
    expect(dereflectSizeFit(sizes()[2], big.capabilities, big.device)).toBe('too_heavy');
    expect(defaultOn(mac(8))).toBeUndefined();
  });

  it("reads the engine's budget: 4.2 GiB for Small and Medium, runs on 16 GB, a bigger number is heavy", () => {
    const small = mac(16);
    const [q2, q3] = sizes();
    // The Mac budget a tile runs with (the same for both sizes), not a footprint of the weights.
    expect(q2.peak_unified_bytes! / EDIT_GIB).toBeCloseTo(4.2, 2);
    expect(q3.peak_unified_bytes! / EDIT_GIB).toBeCloseTo(4.2, 2);
    expect(dereflectSizeFit(q2, small.capabilities, small.device)).toBe('runs');
    expect(dereflectSizeFit(q3, small.capabilities, small.device)).toBe('runs');
    const measuredHigher = { ...q2, peak_unified_bytes: 9 * EDIT_GIB };
    expect(dereflectSizeFit(measuredHigher, small.capabilities, small.device)).toBe('heavy');
  });
});

describe('reflections, where it can run', () => {
  it('has a size that fits from 8 GB up, none at 6 GB and without a device', () => {
    expect(dereflectFit(sizes(), card(8).capabilities, card(8).device)).toBe('some');
    expect(dereflectFit(sizes(), card(6).capabilities, card(6).device)).toBe('none');
    expect(dereflectFit(sizes(), snapshot.capabilities, undefined)).toBe('none');
  });

  it('says what each kind of computer needs', () => {
    expect(dereflectNeed(sizes(), card(6).device)).toEqual({
      where: 'this device',
      need: 'a graphics card with 8 GB of memory',
    });
    expect(dereflectNeed(sizes(), mac(8).device)).toEqual({
      where: 'this Mac',
      need: '16 GB of memory',
    });
    expect(dereflectNeed(sizes(), undefined)).toEqual({
      where: 'this device',
      need: 'Apple Silicon or a CUDA or ROCm graphics card',
    });
  });

  it('writes a size memory need for a card and for a Mac', () => {
    const [small, medium, large] = sizes();
    expect(dereflectNeeds(large, card(16).device)).toBe('needs 16 GB of GPU memory');
    expect(dereflectNeeds(small, card(16).device)).toBe('needs 8 GB of GPU memory');
    expect(dereflectNeeds(medium, mac(16).device)).toBe('needs 16 GB of memory');
  });

  it('says what a size that does not fit needs, and that Large is not offered on a Mac', () => {
    const [small, medium, large] = sizes();
    expect(dereflectMissing(large, card(12).device)).toBe('Needs 16 GB of GPU memory');
    expect(dereflectMissing(medium, mac(8).device)).toBe('Needs a Mac with 16 GB of memory');
    expect(dereflectMissing(large, mac(64).device)).toBe('Not offered on a Mac');
    expect(dereflectNeeds(large, mac(64).device)).toBe('is not offered on a Mac');
    expect(dereflectNeeds(small, mac(16).device)).toBe('needs 16 GB of memory');
  });

  it('dereflectModels excludes coming-soon step models', () => {
    const masked = {
      step_models: (snapshot.edit.step_models ?? []).map((model) =>
        model.task === 'dereflect' ? { ...model, availability: 'coming_soon' as const } : model,
      ),
    };
    expect(dereflectModels(masked)).toEqual([]);
  });
});
