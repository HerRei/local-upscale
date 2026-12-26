import fs from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import rawCatalog from '../../../src/localsr/core/edit_catalog.json';
import { dereflectDefault, dereflectSizeFit } from './dereflect';
import { demoSnapshot } from './demo';
import {
  EDIT_GIB,
  customEditPreviewModel,
  editFitFor,
  editHostMemoryGb,
  editPeakEstimate,
  editPreviewChoice,
  type EditMemoryPreview,
  editReserve,
} from './editing';
import type { Fit } from './plan';
import type { DeviceInfo, EditModel } from './types';

/**
 * The engine's cases (tests/test_edit_memory_parity.py keeps the file current; regenerate with
 * `PYTHONPATH=src .venv/bin/python scripts/refresh_edit_catalog.py --memory`): the fit labels
 * and peaks the window must show, worked out by core/edit_memory.py and core/dereflect.py.
 */
interface Cases {
  live: {
    name: string;
    device: string;
    preferred: string;
    selected: string | null;
    results: EditMemoryPreview[];
  }[];
  reserves: { total: number; unified: boolean; reserve: number }[];
  peaks: Record<string, { unified: number | null; quick: number | null }>;
  fits: { model_id: string; ram_gb: number; quick: boolean; fit: Fit }[];
  host_needs_gb: Record<string, number>;
  host_fits: { model_id: string; ram_gb: number; fit: Fit }[];
  custom: {
    id: string;
    files: { role: string; size_bytes: number }[];
    peak_unified_bytes: number;
    min_unified_memory_gb: number;
    min_vram_gb: number;
  }[];
}

const FIXTURE_PATH = path.resolve(__dirname, '../../../tests/fixtures/edit_memory_cases.json');
const cases = JSON.parse(fs.readFileSync(FIXTURE_PATH, 'utf-8')) as Cases;
const catalog = (
  (Array.isArray(rawCatalog) ? rawCatalog : rawCatalog.models) as unknown as EditModel[]
).map((model) => ({
  ...model,
  installed: false,
  total_size_bytes: 0,
}));
const byId = new Map(catalog.map((model) => [model.model_id, model]));

describe('the desktop selects the worker’s live plan', () => {
  it('does not let the CPU pass as a Reflections device', () => {
    const capabilities = demoSnapshot().capabilities;
    capabilities.system_ram_total = 32 * EDIT_GIB;
    const device = { ...nvidia(32), id: 'cpu', type: 'cpu' };
    const models = catalog.filter((model) => model.task === 'dereflect');
    expect(models.length).toBeGreaterThan(0);
    expect(
      models.every((model) => dereflectSizeFit(model, capabilities, device) === 'too_heavy'),
    ).toBe(true);
    expect(dereflectDefault(models, capabilities, device)).toBeUndefined();
  });

  it.each(cases.live)('$name', ({ preferred, selected, results }) => {
    const choice = editPreviewChoice(results, preferred);
    expect(choice?.model_id ?? null).toBe(selected);
    if (choice?.plan) {
      expect(choice.sizes).toContain(choice.plan.max_dimension);
      expect(choice.available_ram).toBeGreaterThanOrEqual(choice.required_bytes);
    }
    if (choice?.device === 'cpu') {
      const model = byId.get(choice.model_id);
      expect(model?.cpu_only || model?.cpu_fallback).toBe(true);
    }
  });
});

const mac = (gb: number): DeviceInfo => ({
  id: 'mps',
  type: 'mps',
  name: 'Apple GPU',
  total_memory: gb * EDIT_GIB,
  free_memory: gb * EDIT_GIB,
  supports_fp16: true,
  is_integrated: true,
  recommended_tile_sizes: [256],
});

const nvidia = (gb: number): DeviceInfo => ({
  id: 'cuda:0',
  type: 'cuda',
  name: 'NVIDIA GeForce RTX',
  total_memory: gb * EDIT_GIB,
  free_memory: gb * EDIT_GIB,
  supports_fp16: true,
  is_integrated: false,
  recommended_tile_sizes: [256],
});

describe("the window reads the engine's edit memory numbers", () => {
  it("has a peak for every model the engine works out, and the engine's number", () => {
    expect(Object.keys(cases.peaks).sort()).toEqual(
      catalog
        .filter((model) => model.kind !== 'speed_addon' && model.kind !== 'task_addon')
        .map((model) => model.model_id)
        .sort(),
    );
    for (const [id, peaks] of Object.entries(cases.peaks)) {
      const model = byId.get(id)!;
      expect(editPeakEstimate(model), id).toBe(peaks.unified ?? 0);
      expect(editPeakEstimate(model, true), id).toBe(peaks.quick ?? peaks.unified ?? 0);
    }
  });

  it("leaves macOS and other apps the engine's reserve on a Mac", () => {
    const unified = cases.reserves.filter((entry) => entry.unified);
    expect(unified.length).toBeGreaterThan(5);
    for (const entry of unified)
      expect(editReserve(entry.total), String(entry.total)).toBe(entry.reserve);
  });

  it("leaves the system and other apps the engine's reserve beside a dedicated GPU", () => {
    const host = cases.reserves.filter((entry) => !entry.unified);
    expect(host.length).toBeGreaterThan(5);
    for (const entry of host)
      expect(editReserve(entry.total, false), String(entry.total)).toBe(entry.reserve);
  });

  it("judges a CPU-only model by system memory as the engine's host admission does", () => {
    // FLUX.2 klein 4B on a computer with no GPU that can edit: the host marks it `cpu_only`.
    const onCpu = (id: string): EditModel => {
      const model = byId.get(id)!;
      return model.cpu_fallback ? { ...model, cpu_only: true } : model;
    };
    expect(Object.keys(cases.host_needs_gb).sort()).toEqual(
      catalog
        .filter((model) => model.cpu_only || model.cpu_fallback)
        .map((model) => model.model_id)
        .sort(),
    );
    expect(cases.host_fits.length).toBeGreaterThan(5);
    for (const [id, gb] of Object.entries(cases.host_needs_gb)) {
      expect(editHostMemoryGb(onCpu(id)), id).toBe(gb);
    }
    for (const entry of cases.host_fits) {
      const capabilities = demoSnapshot().capabilities;
      capabilities.system_ram_total = entry.ram_gb * EDIT_GIB;
      // Whatever card the computer has: the card's memory plays no part.
      for (const card of [nvidia(4), nvidia(24)]) {
        expect(
          editFitFor(onCpu(entry.model_id), capabilities, card),
          `${entry.model_id} on ${entry.ram_gb} GB with a ${card.total_memory / EDIT_GIB} GB card`,
        ).toBe(entry.fit);
      }
    }
  });

  it("labels every model on every Mac as the engine's numbers say", () => {
    expect(cases.fits.length).toBeGreaterThan(100);
    for (const entry of cases.fits) {
      const model = byId.get(entry.model_id)!;
      const capabilities = demoSnapshot().capabilities;
      capabilities.system_ram_total = entry.ram_gb * EDIT_GIB;
      const device = mac(entry.ram_gb);
      const got =
        model.kind === 'step_model'
          ? dereflectSizeFit(model, capabilities, device)
          : editFitFor(model, capabilities, device, entry.quick);
      expect(got, `${entry.model_id} on ${entry.ram_gb} GB, quick ${entry.quick}`).toBe(entry.fit);
    }
  });

  it("shows the review's examples: Quick Q6_K on 36 GB, Quick Q3_K_S, Small on 16 GB", () => {
    const at = (id: string, gb: number, quick: boolean) =>
      cases.fits.find((e) => e.model_id === id && e.ram_gb === gb && e.quick === quick)!.fit;
    expect(at('qwen_edit_2511_q6_k', 36, false)).toBe('runs');
    expect(at('qwen_edit_2511_q6_k', 36, true)).toBe('heavy');
    expect(at('windowseat_q2', 16, false)).toBe('runs');
    expect(editPeakEstimate(byId.get('qwen_edit_2511_q3_k_s')!, true) / EDIT_GIB).toBeCloseTo(
      13.22,
      2,
    );
    expect(editPeakEstimate(byId.get('windowseat_q2')!) / EDIT_GIB).toBeCloseTo(4.2, 2);
  });

  it('estimates custom file tiers and 512 px peaks identically to the engine and Rust host', () => {
    expect(cases.custom.length).toBeGreaterThanOrEqual(10);
    for (const entry of cases.custom) {
      const sizes = Object.fromEntries(entry.files.map((f) => [f.role, f.size_bytes]));
      const model = customEditPreviewModel('qwen-image-edit-2511', sizes);
      expect(model.peak_unified_bytes, entry.id).toBe(entry.peak_unified_bytes);
      expect(model.min_unified_memory_gb, entry.id).toBe(entry.min_unified_memory_gb);
      expect(model.min_vram_gb, entry.id).toBe(entry.min_vram_gb);
    }
  });
});
