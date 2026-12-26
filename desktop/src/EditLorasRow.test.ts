// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';
import EditLorasRow from './EditLorasRow.svelte';

afterEach(cleanup);
import { demoSnapshot } from './lib/demo';
import {
  EDIT_GIB,
  EDIT_USER_LORAS_FEATURE,
  MAX_USER_LORAS,
  editFitFor,
  editRecommendedSize,
  editSystemMemoryState,
  editUserLoraBytes,
} from './lib/editing';
import {
  formatLoraErrors,
  formatLoraWeight,
  missingLoraBlockReason,
  modelSupportsUserLoras,
  parseLoraWeight,
} from './lib/editLoras';
import type { CapabilityInfo, DeviceInfo, EditModel, EditUserLora } from './lib/types';

function makeModel(overrides: Partial<EditModel> = {}): EditModel {
  const base = demoSnapshot().edit.models[0];
  return { ...base, ...overrides };
}

function makeLora(index: number, overrides: Partial<EditUserLora> = {}): EditUserLora {
  return {
    id: `lora-${index}`,
    name: `style-${index}.safetensors`,
    size_bytes: 128 * 1024 * 1024,
    weight: 1.0,
    missing: false,
    ...overrides,
  };
}

describe('EditLorasRow & Multi-LoRA helpers', () => {
  it('hides completely when the engine lacks edit_user_loras or on Kandinsky with no LoRAs', () => {
    const flux = makeModel({ runtime: undefined });
    const kandinsky = makeModel({
      model_id: 'kandinsky_5_i2i_lite_int8',
      family: 'kandinsky-5-i2i-lite',
      runtime: 'kandinsky5_i2i',
    });

    const noFeature = render(EditLorasRow, {
      model: flux,
      features: ['image_edit'],
      loras: [],
    });
    expect(noFeature.container.textContent?.trim()).toBe('');
    noFeature.unmount();

    const kandEmpty = render(EditLorasRow, {
      model: kandinsky,
      features: ['image_edit', EDIT_USER_LORAS_FEATURE],
      loras: [],
    });
    expect(kandEmpty.container.textContent?.trim()).toBe('');
    kandEmpty.unmount();

    const kandWithLoras = render(EditLorasRow, {
      model: kandinsky,
      features: ['image_edit', EDIT_USER_LORAS_FEATURE],
      loras: [makeLora(1)],
    });
    expect(screen.getByText('LoRAs are unavailable for this model.')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Add LoRAs' })).toBeNull();
    kandWithLoras.unmount();
  });

  it('shows one compact row when empty and lists filenames, sizes, strengths, and cap when populated', async () => {
    const flux = makeModel({ runtime: undefined });
    const onAdd = vi.fn(async () => undefined);
    const onWeight = vi.fn(async () => undefined);
    const onRemove = vi.fn(async () => undefined);

    const view = render(EditLorasRow, {
      model: flux,
      features: [EDIT_USER_LORAS_FEATURE],
      loras: [],
      onAdd,
      onWeight,
      onRemove,
    });
    expect(screen.getByRole('group', { name: 'LoRAs' })).toBeTruthy();
    const addBtn = screen.getByRole('button', { name: 'Add LoRAs' }) as HTMLButtonElement;
    expect(addBtn.disabled).toBe(false);
    expect(screen.queryByRole('list')).toBeNull();

    const two = [
      makeLora(1, { name: 'film-grain.safetensors', size_bytes: 128 * 1024 * 1024, weight: 1.0 }),
      makeLora(2, { name: 'warm-light.safetensors', size_bytes: 256 * 1024 * 1024, weight: 0.75 }),
    ];
    await view.rerender({
      model: flux,
      features: [EDIT_USER_LORAS_FEATURE],
      loras: two,
      onAdd,
      onWeight,
      onRemove,
    });
    expect(screen.getAllByRole('listitem')).toHaveLength(2);
    expect(view.container.querySelector('.edit-loras-meta')?.textContent).toContain('2 ·');

    // Strength edit commits rounded/clamped value on Enter and reverts on Escape.
    const strengthInput = screen.getByLabelText(
      'Strength for warm-light.safetensors',
    ) as HTMLInputElement;
    expect(strengthInput.value).toBe('0.75');
    await fireEvent.input(strengthInput, { target: { value: '1.33' } });
    await fireEvent.keyDown(strengthInput, { key: 'Enter' });
    expect(onWeight).toHaveBeenCalledWith('lora-2', 1.35);

    await fireEvent.input(strengthInput, { target: { value: '9.99' } });
    await fireEvent.keyDown(strengthInput, { key: 'Escape' });
    expect(strengthInput.value).toBe('0.75');

    // Delete key on remove button triggers removal.
    const removeBtn = screen.getByRole('button', { name: 'Remove film-grain.safetensors' });
    await fireEvent.keyDown(removeBtn, { key: 'Delete' });
    expect(onRemove).toHaveBeenCalledWith('lora-1');

    // At 6 adapters, Add is disabled with the at-limit tooltip and 6/6 meta.
    const six = Array.from({ length: MAX_USER_LORAS }, (_, i) => makeLora(i + 1));
    await view.rerender({
      model: flux,
      features: [EDIT_USER_LORAS_FEATURE],
      loras: six,
      onAdd,
      onWeight,
      onRemove,
    });
    const addDisabled = screen.getByRole('button', { name: 'Add LoRAs' }) as HTMLButtonElement;
    expect(addDisabled.disabled).toBe(true);
    expect(addDisabled.getAttribute('title')).toBe('Remove a LoRA to add another.');
    expect(view.container.querySelector('.edit-loras-meta')?.textContent).toContain('6/6 ·');
  });

  it('disables all controls when locked and flags missing LoRA files inline', () => {
    const flux = makeModel({ runtime: undefined });
    const missing = makeLora(1, { name: 'gone.safetensors', missing: true });
    render(EditLorasRow, {
      model: flux,
      features: [EDIT_USER_LORAS_FEATURE],
      loras: [missing],
      locked: true,
      lockReason: 'Wait for the active job to finish.',
    });
    expect((screen.getByRole('button', { name: 'Add LoRAs' }) as HTMLButtonElement).disabled).toBe(
      true,
    );
    const strength = screen.getByLabelText('Strength for gone.safetensors') as HTMLInputElement;
    expect(strength.disabled).toBe(true);
    expect(strength.getAttribute('aria-invalid')).toBe('true');
    expect(
      (screen.getByRole('button', { name: 'Remove gone.safetensors' }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);
    expect(
      screen.getByText('Can’t find gone.safetensors. Remove it and add it again.'),
    ).toBeTruthy();
  });

  it('parses strength values, formats picker errors cleanly, and sums LoRA bytes into fallback memory checks', () => {
    expect(parseLoraWeight('1.23', 1)).toBe(1.25);
    expect(parseLoraWeight('5', 1)).toBe(2);
    expect(parseLoraWeight('-1', 1)).toBe(0);
    expect(parseLoraWeight('abc', 0.75)).toBe(0.75);
    expect(formatLoraWeight(0.5)).toBe('0.50');

    expect(formatLoraErrors([{ code: 'wrong_extension', name: 'bad.pth' }])).toBe(
      'Choose a .safetensors file.',
    );
    expect(
      formatLoraErrors([
        { code: 'duplicate', name: 'a.safetensors' },
        { code: 'invalid', name: 'b.safetensors' },
      ]),
    ).toBe('2 files couldn’t be added. a.safetensors is already added.');
    expect(missingLoraBlockReason([makeLora(1, { name: 'x.safetensors', missing: true })])).toBe(
      'Can’t find x.safetensors. Remove it and add it again.',
    );

    const flux = makeModel({
      model_id: 'flux2_klein_4b_q4_0',
      family: 'flux2-klein-4b',
      runtime: undefined,
      min_unified_memory_gb: 8,
      min_vram_gb: 4,
      peak_unified_bytes: Math.floor(4.5 * EDIT_GIB),
      files: [
        {
          role: 'diffusion',
          filename: 'flux.gguf',
          size_bytes: Math.floor(2.4 * EDIT_GIB),
          sha256: '',
          download_url: '',
        },
        {
          role: 'text_encoder',
          filename: 'te.gguf',
          size_bytes: Math.floor(2.4 * EDIT_GIB),
          sha256: '',
          download_url: '',
        },
        {
          role: 'vae',
          filename: 'vae.safetensors',
          size_bytes: Math.floor(0.3 * EDIT_GIB),
          sha256: '',
          download_url: '',
        },
      ],
    });
    expect(modelSupportsUserLoras(flux, [EDIT_USER_LORAS_FEATURE])).toBe(true);
    expect(modelSupportsUserLoras({ runtime: 'kandinsky5_i2i' }, [EDIT_USER_LORAS_FEATURE])).toBe(
      false,
    );

    const loras = [
      makeLora(1, { size_bytes: 2 * EDIT_GIB }),
      makeLora(2, { size_bytes: 2 * EDIT_GIB }),
    ];
    const loraBytes = editUserLoraBytes(loras);
    expect(loraBytes).toBe(4 * EDIT_GIB);

    const baseCaps = demoSnapshot().capabilities;
    const baseDevice = baseCaps.devices[0];
    const mps: DeviceInfo = {
      ...baseDevice,
      id: 'mps',
      name: 'Apple M1 Pro',
      type: 'mps',
      total_memory: 16 * EDIT_GIB,
      free_memory: 12 * EDIT_GIB,
      is_integrated: true,
    };
    const mac16: CapabilityInfo = {
      ...baseCaps,
      system_ram_total: 16 * EDIT_GIB,
      system_ram_available: 12 * EDIT_GIB,
      devices: [mps],
    };
    const withoutMac = editSystemMemoryState(flux, mac16, mps, 512);
    const withMac = editSystemMemoryState(
      flux,
      mac16,
      mps,
      512,
      undefined,
      undefined,
      0,
      loraBytes,
    );
    expect(withMac.neededBytes).toBeGreaterThan(withoutMac.neededBytes);
    expect(editFitFor(flux, mac16, mps, false, undefined, undefined, 0)).toBe('runs');
    expect(editFitFor(flux, mac16, mps, false, undefined, undefined, loraBytes)).toBe('heavy');
    expect(editFitFor(flux, mac16, mps, false, undefined, undefined, 6 * EDIT_GIB)).toBe(
      'too_heavy',
    );

    const gpu12: DeviceInfo = {
      ...baseDevice,
      id: 'cuda:0',
      name: 'RTX 4070',
      type: 'cuda',
      total_memory: 12 * EDIT_GIB,
      free_memory: 11 * EDIT_GIB,
      is_integrated: false,
    };
    const pcCaps: CapabilityInfo = {
      ...baseCaps,
      system_ram_total: 32 * EDIT_GIB,
      system_ram_available: 24 * EDIT_GIB,
      devices: [gpu12],
    };
    const defaultExpert = {
      textEncoder: 'auto' as const,
      vae: 'auto' as const,
      vramLimitMb: 0,
      allowAnySize: false,
      allowOverMinimum: false,
    };
    expect(editRecommendedSize(flux, pcCaps, gpu12, defaultExpert, undefined, 0)).toBe(1024);
    expect(editRecommendedSize(flux, pcCaps, gpu12, defaultExpert, undefined, loraBytes)).toBe(768);
  });
});
