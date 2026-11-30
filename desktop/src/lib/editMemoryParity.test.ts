import fs from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import rawCatalog from '../../../src/localsr/core/edit_catalog.json';
import { dereflectSizeFit } from './dereflect';
import { demoSnapshot } from './demo';
import { EDIT_GIB, editFitFor, editPeakEstimate, editReserve } from './editing';
import type { Fit } from './plan';
import type { DeviceInfo, EditModel } from './types';

/**
 * The engine's cases (tests/test_edit_memory_parity.py keeps the file current; regenerate with
 * `PYTHONPATH=src .venv/bin/python scripts/refresh_edit_catalog.py --memory`): the fit labels
 * and peaks the window must show, worked out by core/edit_memory.py and core/dereflect.py.
 */
interface Cases {
  reserves: { total: number; unified: boolean; reserve: number }[];
  peaks: Record<string, { unified: number | null; quick: number | null }>;
  fits: { model_id: string; ram_gb: number; quick: boolean; fit: Fit }[];
}

const FIXTURE_PATH = path.resolve(__dirname, '../../../tests/fixtures/edit_memory_cases.json');
const cases = JSON.parse(fs.readFileSync(FIXTURE_PATH, 'utf-8')) as Cases;
const catalog = (rawCatalog as unknown as EditModel[]).map((model) => ({
  ...model,
  installed: false,
  total_size_bytes: 0,
}));
const byId = new Map(catalog.map((model) => [model.model_id, model]));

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

describe("the window reads the engine's edit memory numbers", () => {
  it("has a peak for every model the engine works out, and the engine's number", () => {
    expect(Object.keys(cases.peaks).sort()).toEqual(
      catalog
        .filter((model) => model.kind !== 'speed_addon')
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
    expect(editPeakEstimate(byId.get('windowseat_q2')!) / EDIT_GIB).toBeCloseTo(7.85, 2);
  });
});
