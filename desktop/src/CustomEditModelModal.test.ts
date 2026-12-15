// @vitest-environment jsdom

import { cleanup, render, screen } from '@testing-library/svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';

import CustomEditModelModal from './CustomEditModelModal.svelte';
import { demoSnapshot } from './lib/demo';
import { EDIT_GIB, customEditPreviewModel, type EditExpertState } from './lib/editing';
import type { CapabilityInfo, CustomEditModel, DeviceInfo, EditModel } from './lib/types';

vi.mock('./lib/api', () => ({
  chooseEditModelFile: vi.fn(),
  saveCustomEditModel: vi.fn(),
}));

afterEach(cleanup);

const autoExpert: EditExpertState = {
  textEncoder: 'auto',
  vae: 'auto',
  vramLimitMb: 0,
  allowAnySize: false,
  allowOverMinimum: false,
};

const baseCaps = demoSnapshot().capabilities;

function pcCaps(ramGb: number, availableGb = ramGb - 2, gpuGb = 12): CapabilityInfo {
  const gpu: DeviceInfo = {
    id: 'cuda:0',
    type: 'cuda',
    name: `NVIDIA GPU ${gpuGb} GB`,
    total_memory: gpuGb * EDIT_GIB,
    free_memory: Math.round((gpuGb - 0.5) * EDIT_GIB),
    supports_fp16: true,
    is_integrated: false,
    recommended_tile_sizes: [256],
  };
  return {
    ...baseCaps,
    devices: [
      gpu,
      {
        id: 'cpu',
        type: 'cpu',
        name: 'CPU',
        total_memory: ramGb * EDIT_GIB,
        free_memory: Math.round(availableGb * EDIT_GIB),
        supports_fp16: false,
        is_integrated: false,
        recommended_tile_sizes: [256],
      },
    ],
    system_ram_total: ramGb * EDIT_GIB,
    system_ram_available: Math.round(availableGb * EDIT_GIB),
    system_memory_pressure_level: 'normal',
  };
}

function macCaps(ramGb: number, availableGb = ramGb - 2): CapabilityInfo {
  const mps: DeviceInfo = {
    id: 'mps',
    type: 'mps',
    name: 'Apple GPU',
    total_memory: ramGb * EDIT_GIB,
    free_memory: Math.round(availableGb * EDIT_GIB),
    supports_fp16: true,
    is_integrated: true,
    recommended_tile_sizes: [256],
  };
  return {
    ...pcCaps(ramGb, availableGb, ramGb),
    devices: [
      mps,
      {
        id: 'cpu',
        type: 'cpu',
        name: 'CPU',
        total_memory: ramGb * EDIT_GIB,
        free_memory: Math.round(availableGb * EDIT_GIB),
        supports_fp16: false,
        is_integrated: false,
        recommended_tile_sizes: [256],
      },
    ],
  };
}

function mountWithFiles(
  family: string,
  sizes: { diffusion: number; text_encoder: number; vision?: number; vae: number },
  capabilities: CapabilityInfo,
  expert: EditExpertState = autoExpert,
  liveAvailableRam = 0,
) {
  const customModel: EditModel = customEditPreviewModel(family, sizes);
  const initial: CustomEditModel = {
    family,
    diffusion_path: '/local/diffusion.gguf',
    text_encoder_path: '/local/te.gguf',
    vision_path: sizes.vision ? '/local/vision.gguf' : '',
    vae_path: '/local/vae.safetensors',
  };
  render(CustomEditModelModal, {
    initial,
    customModel,
    capabilities,
    device: capabilities.devices[0],
    expert,
    liveAvailableRam,
    editRuntime: '/engine/sd-cli',
    chooseRuntime: async () => undefined,
    saved: async () => undefined,
    close: () => undefined,
  });
  const fit = screen.getByRole('status');
  const dot = fit.querySelector('i');
  return {
    fit,
    warn: Boolean(dot?.classList.contains('warn')),
    text: fit.textContent?.replace(/\s+/g, ' ').trim() ?? '',
  };
}

describe('CustomEditModelModal fit line', () => {
  it('shows green Fits this computer with GPU memory and recommended px', () => {
    const caps = pcCaps(32, 24, 12);
    const res = mountWithFiles(
      'flux2-klein',
      {
        diffusion: Math.round(4.5 * EDIT_GIB),
        text_encoder: Math.round(2.5 * EDIT_GIB),
        vae: Math.round(0.3 * EDIT_GIB),
      },
      caps,
    );
    expect(res.fit.classList.contains('fit')).toBe(true);
    expect(res.warn).toBe(false);
    expect(res.text).toBe('Fits this computer · needs about 6 GB of GPU memory · edits at 1024 px');
  });

  it('shows amber Needs most of the memory and appends free memory when short', () => {
    const caps = pcCaps(16, 15, 4);
    const res = mountWithFiles(
      'flux2-klein',
      {
        diffusion: Math.round(2.4 * EDIT_GIB),
        text_encoder: Math.round(8.1 * EDIT_GIB),
        vae: Math.round(0.32 * EDIT_GIB),
      },
      caps,
    );
    expect(res.warn).toBe(true);
    expect(res.text).toBe(
      'Needs most of the memory · needs about 13 GB of system memory, this computer has 16 GB · edits at 512 px',
    );

    cleanup();
    const short = mountWithFiles(
      'flux2-klein',
      {
        diffusion: Math.round(2.4 * EDIT_GIB),
        text_encoder: Math.round(8.1 * EDIT_GIB),
        vae: Math.round(0.32 * EDIT_GIB),
      },
      pcCaps(16, 5.9, 4),
    );
    expect(short.warn).toBe(true);
    expect(short.text).toBe(
      'Needs most of the memory · needs about 13 GB of system memory, this computer has 16 GB · edits at 512 px · about 5 GB free right now',
    );
  });

  it('shows amber Larger than this GPU on a 4 GB card when allowed, plus free memory when short', () => {
    const allowed: EditExpertState = { ...autoExpert, allowOverMinimum: true };
    const files = {
      diffusion: Math.round(6.5 * EDIT_GIB),
      text_encoder: Math.round(4.0 * EDIT_GIB),
      vision: Math.round(0.8 * EDIT_GIB),
      vae: Math.round(0.25 * EDIT_GIB),
    };
    const res = mountWithFiles('qwen-image-edit-2511', files, pcCaps(32, 24, 4), allowed);
    expect(res.warn).toBe(true);
    expect(res.text).toBe(
      'Larger than this GPU · needs about 8 GB of GPU memory, the card has 4 GB · edits at 512 px',
    );

    cleanup();
    const short = mountWithFiles('qwen-image-edit-2511', files, pcCaps(32, 5.9, 4), allowed);
    expect(short.warn).toBe(true);
    expect(short.text).toBe(
      'Larger than this GPU · needs about 8 GB of GPU memory, the card has 4 GB · edits at 512 px · about 5 GB free right now',
    );
  });

  it('shows amber Fits this computer with rounded-down free memory when a fitting model is tight right now', () => {
    const res = mountWithFiles(
      'mage-flow-edit-turbo',
      {
        diffusion: Math.round(3.15 * EDIT_GIB),
        text_encoder: Math.round(2.33 * EDIT_GIB),
        vision: Math.round(0.42 * EDIT_GIB),
        vae: Math.round(0.32 * EDIT_GIB),
      },
      pcCaps(24, 5.9, 4),
    );
    expect(res.warn).toBe(true);
    expect(res.text).toBe(
      'Fits this computer · needs about 14 GB of system memory · edits at 1024 px · about 5 GB free right now',
    );
  });

  it('shows amber Too heavy for system memory and GPU/Mac limits', () => {
    const heavySys = mountWithFiles(
      'qwen-image-2.1',
      {
        diffusion: 14 * EDIT_GIB,
        text_encoder: 5 * EDIT_GIB,
        vision: 1 * EDIT_GIB,
        vae: 256 * 1024 ** 2,
      },
      pcCaps(16, 12, 4),
      { ...autoExpert, allowOverMinimum: true },
    );
    expect(heavySys.warn).toBe(true);
    expect(heavySys.text).toBe(
      'Too heavy for this computer · needs about 21 GB of system memory, this computer has 16 GB',
    );

    cleanup();
    const heavyGpu = mountWithFiles(
      'qwen-image-edit-2511',
      {
        diffusion: Math.round(6.5 * EDIT_GIB),
        text_encoder: Math.round(4.0 * EDIT_GIB),
        vision: Math.round(0.8 * EDIT_GIB),
        vae: Math.round(0.25 * EDIT_GIB),
      },
      pcCaps(32, 24, 4),
      autoExpert,
    );
    expect(heavyGpu.warn).toBe(true);
    expect(heavyGpu.text).toBe(
      'Too heavy for this computer · needs about 8 GB of GPU memory, the card has 4 GB',
    );
  });

  it('uses this Mac and memory on Apple Silicon', () => {
    const fits = mountWithFiles(
      'flux2-klein',
      {
        diffusion: Math.round(2.4 * EDIT_GIB),
        text_encoder: Math.round(2.3 * EDIT_GIB),
        vae: Math.round(0.3 * EDIT_GIB),
      },
      macCaps(24, 20),
    );
    expect(fits.warn).toBe(false);
    expect(fits.text).toBe('Fits this computer · needs about 16 GB of memory · edits at 512 px');

    cleanup();
    const heavy = mountWithFiles(
      'qwen-image-edit-2511',
      {
        diffusion: Math.round(11.0 * EDIT_GIB),
        text_encoder: Math.round(4.5 * EDIT_GIB),
        vision: Math.round(0.8 * EDIT_GIB),
        vae: Math.round(0.25 * EDIT_GIB),
      },
      macCaps(24, 22),
    );
    expect(heavy.warn).toBe(true);
    expect(heavy.text).toBe(
      'Needs most of the memory · needs about 24 GB of memory, this Mac has 24 GB · edits at 512 px',
    );
  });
});
