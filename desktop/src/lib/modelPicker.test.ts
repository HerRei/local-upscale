import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import { pickerOptions } from './modelPicker';
import type { CatalogModel, DeviceInfo } from './types';

const base = demoSnapshot().catalog.models[0];

function model(id: string, patch: Partial<CatalogModel> = {}): CatalogModel {
  return {
    ...structuredClone(base),
    model_id: id,
    name: id.toUpperCase(),
    display_name: id.toUpperCase(),
    role: `Good for ${id}`,
    installed: true,
    size_bytes: 30_000_000,
    native_scale: 4,
    vram_estimate_mb: 100,
    support_tier: 'stable',
    commercial_use_allowed: true,
    ...patch,
  };
}

const device = (gb: number): DeviceInfo =>
  ({ id: 'cuda:0', type: 'cuda', name: 'GPU', total_memory: gb * 1024 ** 3 }) as DeviceInfo;

const library = ['a', 'b', 'c', 'd', 'e', 'f'].map((id) => model(id));
const ids = (options: { modelId: string }[]) => options.map((option) => option.modelId);

describe('pickerOptions', () => {
  it("Quick's, Best's, then library order", () => {
    const options = pickerOptions({
      models: library,
      quickId: 'c',
      bestId: 'e',
      chosenId: 'c',
      device: device(16),
      scale: 4,
    });
    expect(ids(options)).toEqual(['c', 'e', 'a', 'b']);
    expect(options[0].presets).toEqual(['quick']);
    expect(options[1].presets).toEqual(['best']);
    expect(options[2].presets).toEqual([]);
    expect(options.map((option) => option.role)).toEqual([
      'Good for c',
      'Good for e',
      'Good for a',
      'Good for b',
    ]);
    // A model that both presets use carries both pills.
    expect(
      pickerOptions({
        models: library,
        quickId: 'a',
        bestId: 'a',
        chosenId: 'a',
        device: device(16),
        scale: 4,
      })[0].presets,
    ).toEqual(['quick', 'best']);
  });

  it('four at most, and the chosen model is always among them', () => {
    const options = pickerOptions({
      models: library,
      quickId: 'a',
      bestId: 'b',
      chosenId: 'f',
      device: device(16),
      scale: 4,
    });
    expect(options).toHaveLength(4);
    expect(ids(options)).toEqual(['a', 'b', 'c', 'f']);
    expect(options.find((option) => option.modelId === 'f')!.chosen).toBe(true);
    // The order does not move when another model is chosen.
    const other = pickerOptions({
      models: library,
      quickId: 'a',
      bestId: 'b',
      chosenId: 'c',
      device: device(16),
      scale: 4,
    });
    expect(ids(other)).toEqual(['a', 'b', 'c', 'd']);
    // Fewer models than the limit: all of them.
    expect(
      ids(
        pickerOptions({
          models: library.slice(0, 2),
          chosenId: 'a',
          device: device(16),
          scale: 4,
        }),
      ),
    ).toEqual(['a', 'b']);
  });

  it('a too heavy model is disabled, and left out unless chosen', () => {
    const heavy = model('heavy', { vram_estimate_mb: 40_000 });
    const models = [heavy, ...library];
    const left = pickerOptions({
      models,
      quickId: 'a',
      bestId: 'b',
      chosenId: 'a',
      device: device(16),
      scale: 4,
    });
    expect(ids(left)).toEqual(['a', 'b', 'c', 'd']);
    const chosen = pickerOptions({
      models,
      quickId: 'a',
      bestId: 'b',
      chosenId: 'heavy',
      device: device(16),
      scale: 4,
    });
    const entry = chosen.find((option) => option.modelId === 'heavy')!;
    expect(entry.disabled).toBe(true);
    expect(entry.disabledReason).toBe('Too heavy for this device');
    expect(entry.chosen).toBe(true);
    expect(chosen).toHaveLength(4);
    // A model the caller blocks follows the same rule, with its own reason.
    const blocked = pickerOptions({
      models: library,
      chosenId: 'b',
      device: device(16),
      scale: 4,
      blocked: (candidate) => (candidate.model_id === 'b' ? 'Not for a preset' : ''),
    });
    expect(blocked.find((option) => option.modelId === 'b')).toMatchObject({
      disabled: true,
      disabledReason: 'Not for a preset',
    });
    expect(
      ids(
        pickerOptions({
          models: library,
          chosenId: 'a',
          device: device(16),
          scale: 4,
          blocked: (candidate) => (candidate.model_id === 'b' ? 'Not for a preset' : ''),
        }),
      ),
    ).not.toContain('b');
  });

  it('lines for installed, missing, Labs, heavy and a smaller scale', () => {
    const models = [
      model('installed'),
      model('missing', { installed: false, size_bytes: 464_000_000 }),
      model('labs', { support_tier: 'labs', commercial_use_allowed: false }),
      model('heavy', { vram_estimate_mb: 14_000 }),
      model('small', { native_scale: 2 }),
    ];
    const notes = (patch: { scale: number }) =>
      Object.fromEntries(
        pickerOptions({
          models,
          chosenId: 'installed',
          device: device(16),
          limit: 8,
          ...patch,
        }).map((option) => [option.modelId, option.notes]),
      );
    const at4 = notes({ scale: 4 });
    expect(at4.installed).toEqual([]);
    expect(at4.missing).toEqual(['464 MB download']);
    expect(at4.labs).toEqual(['Labs', 'Non-commercial']);
    expect(at4.heavy).toEqual(['Heavy here']);
    expect(at4.small).toEqual(['up to 2×']);
    // At 2× a model that reaches it says nothing; a fix has no scale.
    expect(notes({ scale: 2 }).small).toEqual([]);
    expect(notes({ scale: 1 }).small).toEqual([]);
  });

  it('an own file is listed first', () => {
    const options = pickerOptions({
      models: library,
      quickId: 'a',
      bestId: 'b',
      chosenId: '__custom__',
      own: { id: '__custom__', name: 'my-model.safetensors', line: 'Your own file' },
      device: device(16),
      scale: 4,
    });
    expect(options[0]).toMatchObject({
      modelId: '__custom__',
      name: 'my-model.safetensors',
      role: 'Your own file',
      chosen: true,
      own: true,
      disabled: false,
    });
    expect(ids(options)).toEqual(['__custom__', 'a', 'b', 'c']);
    expect(options).toHaveLength(4);
    // A bundle (Labs) takes the same place.
    expect(
      pickerOptions({
        models: library,
        chosenId: 'kandinsky',
        own: { id: 'kandinsky', name: 'Kandinsky ImageSR', line: 'Labs' },
        device: device(16),
        scale: 4,
      })[0].role,
    ).toBe('Labs');
  });

  it('pickerOptions excludes coming-soon stand-ins even if named as preset or chosen', () => {
    const soon = model('stand_in', { availability: 'coming_soon' });
    const options = pickerOptions({
      models: [soon, ...library],
      quickId: soon.model_id,
      bestId: 'b',
      chosenId: soon.model_id,
      device: device(16),
      scale: 4,
    });
    expect(options.some((option) => option.modelId === soon.model_id)).toBe(false);
  });
});
