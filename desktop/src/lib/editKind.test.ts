import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import { EDIT_GIB } from './editing';
import { editHint, editKind } from './editKind';
import type { DeviceInfo, EditKindRule, EditModel } from './types';

const KINDS: EditKindRule[] = [
  {
    kind: 'remove',
    family: 'flux2-klein-4b',
    words: ['remove', 'erase', 'delete', 'get rid of'],
  },
  {
    kind: 'restyle',
    family: 'flux2-klein-4b',
    words: ['black and white', 'black-and-white', 'monochrome', 'snow', 'replace', 'sketch'],
  },
  {
    kind: 'light',
    family: 'qwen-image-edit-2511',
    words: ['light', 'evening', 'sunset', 'sky', 'shadows', 'night'],
  },
];

const gpu = (id: string, gb: number): DeviceInfo => ({
  id,
  type: id === 'mps' ? 'mps' : 'cuda',
  name: id === 'mps' ? 'Apple GPU' : `Card ${gb} GB`,
  total_memory: gb * EDIT_GIB,
  free_memory: gb * EDIT_GIB,
  supports_fp16: true,
  is_integrated: id === 'mps',
  recommended_tile_sizes: [256, 512],
});

describe('editKind and editHint (W-12)', () => {
  it.each([
    ['remove the cable', 'remove', 'flux2-klein-4b'],
    ['Remove the white car from the street.', 'remove', 'flux2-klein-4b'],
    ['Get rid of the lamp post', 'remove', 'flux2-klein-4b'],
    ['Convert to black-and-white', 'restyle', 'flux2-klein-4b'],
    ['warmer evening light', 'light', 'qwen-image-edit-2511'],
    ['Make the sky look like sunset', 'light', 'qwen-image-edit-2511'],
  ] as const)(
    '"remove the cable" reads as remove, "warmer evening light" as light (%s -> %s)',
    (instruction, kind, family) => {
      expect(editKind(instruction, KINDS)).toMatchObject({ kind, family });
    },
  );

  it('ignores partial words, neutral instructions, and colour modifiers like light blue', () => {
    expect(editKind('Make it lighter', KINDS)).toBeUndefined();
    expect(editKind('Paint the door light blue', KINDS)).toBeUndefined();
    expect(editKind('Make the sign red', KINDS)).toBeUndefined();
    expect(editKind('remove the cable', [])).toBeUndefined();
  });

  it('two kinds in one instruction give no hint', () => {
    expect(editKind('remove the shadows from the wall', KINDS)).toBeUndefined();
    expect(editKind('replace the sky with sunset', KINDS)).toBeUndefined();

    const snap = demoSnapshot();
    const capabilities = { ...snap.capabilities, system_ram_total: 48 * EDIT_GIB };
    const mac48 = gpu('mps', 48);
    const qwen = snap.edit.models.find((m) => m.model_id === 'qwen_edit_2511_q4_k_m')!;
    expect(
      editHint({
        enabled: true,
        instruction: 'remove the shadows from the wall',
        kinds: KINDS,
        models: snap.edit.models,
        currentModel: qwen,
        capabilities,
        device: mac48,
      }),
    ).toBeNull();
  });

  it('no hint when the family does not fit this computer', () => {
    const snap = demoSnapshot();
    const capabilities = { ...snap.capabilities, system_ram_total: 16 * EDIT_GIB };
    const gpu4 = gpu('cuda:0', 4);
    const flux = snap.edit.models.find((m) => m.model_id === 'flux2_klein_4b_q4_0')!;
    // On a 4 GB discrete card, Qwen Image Edit (min 8 GB VRAM) does not fit.
    expect(
      editHint({
        enabled: true,
        instruction: 'warmer evening light',
        kinds: KINDS,
        models: snap.edit.models,
        currentModel: flux,
        capabilities,
        device: gpu4,
      }),
    ).toBeNull();
  });

  it('returns the fitting model, tooltip copy, and download size when not installed', () => {
    const snap = demoSnapshot();
    const capabilities = { ...snap.capabilities, system_ram_total: 48 * EDIT_GIB };
    const mac48 = gpu('mps', 48);
    const models: EditModel[] = snap.edit.models.map((m) => ({ ...m, installed: false }));
    const qwen = models.find((m) => m.model_id === 'qwen_edit_2511_q4_k_m')!;

    const hint = editHint({
      enabled: true,
      instruction: 'remove the cable',
      kinds: KINDS,
      models,
      currentModel: qwen,
      capabilities,
      device: mac48,
    });
    expect(hint).not.toBeNull();
    expect(hint?.kind).toBe('remove');
    expect(hint?.family).toBe('flux2-klein-4b');
    expect(hint?.familyName).toBe('FLUX.2 klein 4B');
    expect(hint?.model.model_id).toBe('flux2_klein_4b_q8_0');
    expect(hint?.tip).toBe(
      'For taking things out of a picture, FLUX.2 klein 4B did better than Qwen Image Edit 2511 in our blind comparison.',
    );
    expect(hint?.actionLabel).toMatch(/^Use it · \d/);

    // No hint when Labs Suggestions is off or own edit model is chosen.
    expect(
      editHint({
        enabled: false,
        instruction: 'remove the cable',
        kinds: KINDS,
        models,
        currentModel: qwen,
        capabilities,
        device: mac48,
      }),
    ).toBeNull();
    expect(
      editHint({
        enabled: true,
        instruction: 'remove the cable',
        kinds: KINDS,
        models,
        currentModel: { ...qwen, model_id: '__custom__' },
        capabilities,
        device: mac48,
      }),
    ).toBeNull();
  });
});
