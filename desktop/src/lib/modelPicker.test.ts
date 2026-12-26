import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import type { EditMemoryPreview } from './editing';
import { formatBytes } from './format';
import {
  editFamilySize,
  editModelPickerOptions,
  editSizePickerOptions,
  pickerOptions,
  type EditPickContext,
  type PickerOption,
} from './modelPicker';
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

// GUI check 18 Dec, item 9: the Edit model list names each family once, with the size it would
// use, and keeps its order while the memory check runs.
describe('Edit model list: one entry per family', () => {
  const EDIT_GIB = 1024 ** 3;
  const mac = (gb: number): DeviceInfo =>
    ({
      id: 'mps',
      type: 'mps',
      name: 'Fixture GPU',
      total_memory: gb * EDIT_GIB - 32 * 1024 ** 2,
      free_memory: (gb - 1) * EDIT_GIB,
      supports_fp16: true,
      is_integrated: true,
      recommended_tile_sizes: [256],
    }) as DeviceInfo;
  const editContext = (gb: number, patch: Partial<EditPickContext> = {}): EditPickContext => {
    const snapshot = demoSnapshot();
    snapshot.capabilities.system_ram_total = gb * EDIT_GIB;
    return { snapshot, device: mac(gb), ...patch };
  };
  const sub = (option: PickerOption) =>
    [option.role, ...(option.disabledReason ? [option.disabledReason] : option.notes)]
      .filter(Boolean)
      .join(' · ');
  const bytesOf = (context: EditPickContext, id: string) =>
    formatBytes(
      context.snapshot.edit.models.find((model) => model.model_id === id)!.total_size_bytes,
    );
  const plan = {
    max_dimension: 1024,
    required_ram: 1,
    reserve_ram: 1,
    gpu_budget: 1,
    text_encoder: 'gpu' as const,
    vae: 'gpu' as const,
    offload: false,
  };
  const answer = (id: string, runs: boolean, reason = runs ? '' : 'memory'): EditMemoryPreview =>
    ({
      model_id: id,
      device: 'mps',
      plan: runs ? plan : null,
      automatic: false,
      reason,
      message: runs ? '' : `${id} needs more memory.`,
    }) as EditMemoryPreview;

  it('one entry per edit family', () => {
    const options = editModelPickerOptions(editContext(36), '');
    expect(options.map((option) => option.name)).toEqual([
      'Qwen Image Edit 2511',
      'FLUX.2 klein 4B',
      'Mage-Flow-Edit-Turbo',
      'FLUX.3 Image Klein',
      'Kandinsky 5.0 I2I Lite',
      'LocalSR Edit',
    ]);
    expect(new Set(options.map((option) => option.modelId)).size).toBe(options.length);
    expect(options.at(-1)?.soon).toBe(true);
  });

  it('the entry names the size it would use', () => {
    const context = editContext(36);
    const qwen = () =>
      editModelPickerOptions(context, chosen).find(
        (option) => option.name === 'Qwen Image Edit 2511',
      )!;
    let chosen = '';
    // Not chosen, nothing installed: the size recommended for this Mac.
    expect(qwen().modelId).toBe('qwen_edit_2511_q3_k_s');
    expect(sub(qwen())).toBe(
      `Compact · Q3_K_S · ${bytesOf(context, 'qwen_edit_2511_q3_k_s')} download`,
    );
    expect(qwen().chosen).toBe(false);
    // An installed size that fits wins over the recommended one; installed has no download.
    context.snapshot.edit.models.find(
      (model) => model.model_id === 'qwen_edit_2511_q2_k',
    )!.installed = true;
    expect(qwen().modelId).toBe('qwen_edit_2511_q2_k');
    expect(sub(qwen())).toBe('Compact · Q2_K');
    // The chosen size when the family is the current one.
    chosen = 'qwen_edit_2511_q6_k';
    expect(qwen().modelId).toBe('qwen_edit_2511_q6_k');
    expect(qwen().chosen).toBe(true);
    expect(sub(qwen())).toBe(
      `High detail · Q6_K · ${bytesOf(context, 'qwen_edit_2511_q6_k')} download`,
    );
    // The same choice when a family is chosen from the list.
    expect(editFamilySize('qwen-image-edit-2511', chosen, context)?.model_id).toBe(
      'qwen_edit_2511_q6_k',
    );
    expect(editFamilySize('flux2-klein-4b', chosen, context)?.model_id).toBe('flux2_klein_4b_q8_0');
    // A family is disabled only when none of its sizes fits; INT8 is named once.
    const small = editModelPickerOptions(editContext(8), '');
    expect(small.find((option) => option.name === 'Qwen Image Edit 2511')?.disabled).toBe(true);
    expect(small.find((option) => option.name === 'FLUX.2 klein 4B')?.disabled).toBe(false);
    expect(sub(small.find((option) => option.name === 'Kandinsky 5.0 I2I Lite')!)).toMatch(
      /^INT8 · /,
    );
  });

  it('entries keep their order while memory is checked', () => {
    const order = (options: PickerOption[]) => options.map((option) => option.name);
    const pending = editModelPickerOptions(editContext(36, { previews: [] }), '');
    const answered = editModelPickerOptions(
      editContext(36, {
        previews: [
          answer('qwen_edit_2511_small', false),
          answer('qwen_edit_2511_q2_k', false),
          answer('qwen_edit_2511_q3_k_s', false),
          answer('qwen_edit_2511_q4_k_m', false),
          answer('qwen_edit_2511_q5_k_m', false),
          answer('qwen_edit_2511_q6_k', false),
          answer('qwen_edit_2511_q8_0', false),
          answer('flux2_klein_4b_q4_0', true),
          answer('flux2_klein_4b_q8_0', true),
          answer('mage_flow_edit_turbo_q6_k', true),
          answer('flux3_image_klein_q4_k_m', true),
          answer('flux3_image_klein_q8_0', true),
          answer('kandinsky_5_i2i_lite_int8', false),
        ],
      }),
      '',
    );
    expect(order(answered)).toEqual(order(pending));
    // While the answer is pending nothing is disabled for it: Qwen fits by the estimate.
    expect(pending.find((option) => option.name === 'Qwen Image Edit 2511')?.disabled).toBe(false);
    expect(sub(pending[0])).not.toContain('Checking memory');
    // The answer that no Qwen size fits disables it, with the worker's reason.
    const qwen = answered.find((option) => option.name === 'Qwen Image Edit 2511')!;
    expect(qwen.disabled).toBe(true);
    expect(qwen.title).toMatch(/needs more memory/);
    // A failed check (unknown memory) falls back to the estimate, as while pending.
    const failed = editModelPickerOptions(
      editContext(36, {
        previews: [answer('qwen_edit_2511_q3_k_s', false, 'unknown_memory')],
      }),
      '',
    );
    expect(failed.find((option) => option.name === 'Qwen Image Edit 2511')?.disabled).toBe(false);
  });

  it('the Size list: every size smallest first, by its word and quantisation', () => {
    const context = editContext(36);
    context.snapshot.edit.models.find(
      (model) => model.model_id === 'qwen_edit_2511_q2_k',
    )!.installed = true;
    const sizes = editSizePickerOptions('qwen-image-edit-2511', 'qwen_edit_2511_q2_k', context);
    expect(sizes.map((option) => `${option.name} ${option.suffix?.trim() ?? ''}`)).toEqual([
      'Small Q2_K mix',
      'Compact Q2_K',
      'Compact Q3_K_S',
      'Balanced Q4_K_M',
      'High detail Q5_K_M',
      'High detail Q6_K',
      'Full detail Q8_0',
    ]);
    expect(sizes.filter((option) => option.chosen).map((option) => option.modelId)).toEqual([
      'qwen_edit_2511_q2_k',
    ]);
    expect(sub(sizes[1])).toBe('Installed');
    expect(sub(sizes[2])).toBe(
      `${bytesOf(context, 'qwen_edit_2511_q3_k_s')} download · Recommended`,
    );
    expect(sizes.at(-1)?.disabled).toBe(true);
    // One size: no list.
    expect(editSizePickerOptions('mage-flow-edit-turbo', '', context)).toEqual([]);
  });
});
