import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import {
  FINISH_STEPS,
  faceDetectors,
  faceFit,
  faceModel,
  faceNeed,
  finishBlock,
  grainAmount,
  grainColour,
  grainSize,
  grainSizeLabel,
  finishDefault,
  finishRows,
  finishTip,
  finishValue,
  sharpenLabel,
  splitFinishRows,
  textValue,
  textValueTitle,
  type FinishContext,
} from './finishRows';
import type { DeviceInfo } from './types';

const ALL_FEATURES = ['image_dehalo', 'image_sharpen', 'film_grain', 'image_text'];

const context = (overrides: Partial<FinishContext> = {}): FinishContext => ({
  media: 'image',
  preservingHdr: false,
  enlarges: true,
  hdrSource: false,
  ...overrides,
});

describe('finishRows', () => {
  it('rows come in registry order and only for listed features', () => {
    expect(finishRows('image', ALL_FEATURES).map((row) => row.id)).toEqual([
      'text',
      'dehalo',
      'sharpen',
      'grain',
    ]);
    expect(finishRows('image', ['image_sharpen']).map((row) => row.id)).toEqual(['sharpen']);
    expect(finishRows('image', []).map((row) => row.id)).toEqual([]);
    // Faces comes after Text (orders 2 and 1) and before Dehalo, and only with a catalog model.
    const features = [...ALL_FEATURES, 'image_faces'];
    expect(finishRows('image', features, [], ['faces']).map((row) => row.id)).toEqual([
      'text',
      'faces',
      'dehalo',
      'sharpen',
      'grain',
    ]);
    expect(finishRows('image', features, [], []).map((row) => row.id)).not.toContain('faces');
    // Text is for photos only; a video gets the other three.
    expect(finishRows('video', ALL_FEATURES).map((row) => row.id)).toEqual([
      'dehalo',
      'sharpen',
      'grain',
    ]);
    expect(FINISH_STEPS).toHaveLength(5);
  });

  it('a stored step keeps its row without the feature', () => {
    expect(finishRows('image', [], ['dehalo']).map((row) => row.id)).toEqual(['dehalo']);
    // A step the media kind never runs is not brought back by a stale entry.
    expect(finishRows('video', [], ['text']).map((row) => row.id)).toEqual([]);
  });

  it('carries Labs on Faces only', () => {
    const rows = finishRows('image', [...ALL_FEATURES, 'image_faces'], [], ['faces']);
    expect(rows.filter((row) => row.tag === 'Labs').map((row) => row.id)).toEqual(['faces']);
  });

  it('the default entry of each step', () => {
    expect(finishDefault('dehalo')).toEqual({ step: 'dehalo', params: { strength: 1 } });
    expect(finishDefault('sharpen')).toEqual({ step: 'sharpen', params: { strength: 0.5 } });
    expect(finishDefault('grain')).toEqual({
      step: 'grain',
      params: { strength: 25, size: 1, colour: false },
    });
    expect(finishDefault('text')).toEqual({ step: 'text' });
    expect(finishDefault('faces')).toEqual({ step: 'faces', params: { strength: 0.7 } });
    expect(
      finishDefault('faces', { model_id: 'face-1' } as Parameters<typeof finishDefault>[1]),
    ).toEqual({ step: 'faces', model_id: 'face-1', params: { strength: 0.7 } });
    expect(JSON.stringify(finishDefault('grain'))).not.toContain('seed');
  });

  it('Natural sharpen at 0.5 reads Medium and at 0.6 reads 60%', () => {
    const entry = (strength: number) => ({ step: 'sharpen', params: { strength } });
    expect(finishValue({ id: 'sharpen' }, entry(0.5))).toBe('Medium');
    expect(finishValue({ id: 'sharpen' }, entry(0.6))).toBe('60%');
    expect(finishValue({ id: 'sharpen' }, entry(0.25))).toBe('Light');
    expect(sharpenLabel(1)).toBe('Full');
    expect(finishValue({ id: 'sharpen' }, { step: 'sharpen' })).toBe('Medium');
    expect(finishValue({ id: 'dehalo' }, { step: 'dehalo' })).toBe('Full');
    expect(finishValue({ id: 'dehalo' }, { step: 'dehalo', params: { strength: 0.55 } })).toBe(
      '55%',
    );
    expect(finishValue({ id: 'grain' }, finishDefault('grain'))).toBe('25%');
    expect(finishValue({ id: 'faces' }, finishDefault('faces'))).toBe('70%');
    expect(finishValue({ id: 'text' }, finishDefault('text'))).toBe('');
  });

  it('gives Dehalo its own stop titles without "of the fix"', () => {
    const [dehalo] = finishRows('image', ['image_dehalo']);
    expect(dehalo.choice?.options.map((option) => [option.label, option.title])).toEqual([
      ['Light', '40 %'],
      ['Medium', '70 %'],
      ['Full', '100 %'],
    ]);
    for (const row of finishRows('image', ALL_FEATURES)) {
      for (const option of row.choice?.options ?? []) {
        expect(option.title).not.toContain('of the fix');
      }
    }
  });

  it('Text is blocked without an enlargement and the others are not', () => {
    const same = context({ enlarges: false });
    expect(finishBlock({ id: 'text' }, same)).toBe(
      'Needs an enlargement: at Same size the text is not redrawn.',
    );
    expect(finishBlock({ id: 'text' }, context())).toBe('');
    for (const id of ['dehalo', 'sharpen', 'grain'] as const) {
      expect(finishBlock({ id }, same)).toBe('');
    }
  });

  it('HDR preservation blocks Dehalo, Natural sharpen and Film grain on a video only', () => {
    const video = context({ media: 'video', preservingHdr: true });
    const photo = context({ media: 'image', preservingHdr: true });
    for (const id of ['dehalo', 'sharpen', 'grain'] as const) {
      expect(finishBlock({ id }, video)).toBe('Not available while HDR is preserved.');
      expect(finishBlock({ id }, photo)).toBe('');
    }
    expect(finishBlock({ id: 'faces' }, context({ media: 'video', hdrSource: true }))).toBe(
      'Not for HDR video.',
    );
    expect(finishBlock({ id: 'faces' }, context({ media: 'image', hdrSource: true }))).toBe('');
  });

  it('a stored row of an engine without the feature says to update', () => {
    expect(finishBlock({ id: 'dehalo' }, context({ listed: false }))).toBe(
      'This engine cannot do this. Update LocalSR.',
    );
    expect(finishBlock({ id: 'dehalo' }, context({ listed: true }))).toBe('');
  });
});

describe('Film grain values', () => {
  it('reads the stored amount, size and colour, with the defaults', () => {
    expect(grainAmount(undefined)).toBe(25);
    expect(grainSize(undefined)).toBe(1);
    expect(grainColour(undefined)).toBe(false);
    const entry = { step: 'grain', params: { strength: 40, size: 2.5, colour: true } };
    expect(grainAmount(entry)).toBe(40);
    expect(grainSize(entry)).toBe(2.5);
    expect(grainColour(entry)).toBe(true);
  });

  it('keeps the values inside the registry limits', () => {
    expect(grainAmount({ params: { strength: 400 } })).toBe(100);
    expect(grainAmount({ params: { strength: 0 } })).toBe(5);
    expect(grainSize({ params: { size: 40 } })).toBe(8);
    expect(grainSize({ params: { size: 0.2 } })).toBe(1);
  });

  it('prints the size as 1 px and 2.5 px', () => {
    expect(grainSizeLabel(1)).toBe('1 px');
    expect(grainSizeLabel(2.5)).toBe('2.5 px');
    expect(grainSizeLabel(8)).toBe('8 px');
  });

  it('is a row with an amount, a size and a Colour check', () => {
    const [row] = finishRows('image', ['film_grain']);
    expect(row.id).toBe('grain');
    expect(row.amount).toMatchObject({ min: 5, max: 100, step: 5 });
    expect(row.size).toMatchObject({ min: 1, max: 8, step: 0.5 });
    expect(row.colour).toBe(true);
    expect(row.title).toBe('Adds grain to the finished picture.');
    expect(finishRows('video', ['film_grain'])[0].title).toBe('Adds grain to the finished video.');
  });
});

describe('finishTip', () => {
  it('names only the rows that are offered', () => {
    const photo = finishTip('image', ['text', 'dehalo', 'sharpen', 'grain']);
    expect(photo.startsWith('What is done to the finished picture, after the fixes')).toBe(true);
    expect(photo).toContain('Text blends in a plain enlargement of detected lettering');
    expect(photo).toContain('Natural sharpen makes edges crisper without rims');
    expect(photo).not.toContain('Faces restores');
    expect(photo.endsWith('None of them is saved in a recipe.')).toBe(true);
    expect(finishTip('image', ['dehalo'])).not.toContain('Film grain');
  });

  it('says video, the file size of grain and the HDR limit for a video', () => {
    const video = finishTip('video', ['dehalo', 'sharpen', 'grain']);
    expect(video).toContain('the finished video');
    expect(video).not.toContain('Text keeps');
    expect(video).toContain('Grain makes the file larger: at strength 30 about four times.');
    expect(video).toContain('They are not available while HDR is preserved.');
    expect(finishTip('video', ['dehalo'])).not.toContain('Grain makes the file larger');
  });
});

describe('splitFinishRows', () => {
  const rows = finishRows('image', ALL_FEATURES);
  it('with two or more unticked rows the list is one line until it is opened', () => {
    const none = splitFinishRows(rows, () => false, false);
    expect(none.shown).toEqual([]);
    expect(none.hiddenCount).toBe(4);
    expect(splitFinishRows(rows, () => false, true).shown).toHaveLength(4);
  });

  it('a ticked row is never hidden and one unticked row is not hidden', () => {
    const one = splitFinishRows(rows, (row) => row.id === 'sharpen', false);
    expect(one.shown.map((row) => row.id)).toEqual(['sharpen']);
    expect(one.hiddenCount).toBe(3);
    const nearlyAll = splitFinishRows(rows, (row) => row.id !== 'text', false);
    expect(nearlyAll.shown).toHaveLength(4);
    expect(nearlyAll.hiddenCount).toBe(0);
  });
});

describe("the Faces row's model", () => {
  const catalog = demoSnapshot().catalog.models;
  const device = (total: number, type: 'mps' | 'cpu' | 'cuda' = 'mps'): DeviceInfo =>
    ({ id: type, type, name: type, total_memory: total, free_memory: total }) as DeviceInfo;

  it('is the catalog model of purpose face_recovery', () => {
    expect(faceModel(catalog)?.model_id).toBe('localsr_faces_x1');
    expect(
      faceModel(catalog.filter((model) => model.model_id !== 'localsr_faces_x1')),
    ).toBeUndefined();
    expect(faceModel([])).toBeUndefined();
  });

  it('runs or is too heavy for the device, never heavy', () => {
    const model = faceModel(catalog);
    const need = (model?.vram_estimate_mb ?? 0) * 1024 * 1024;
    expect(faceFit(model, device(need * 4))).toBe('runs');
    // Between two thirds and all of the memory is `heavy` elsewhere, and runs here.
    expect(faceFit(model, device(need * 1.2))).toBe('runs');
    expect(faceFit(model, device(need * 0.9))).toBe('too_heavy');
    expect(faceFit(model, undefined)).toBe('unknown');
    expect(faceFit(undefined, device(need))).toBe('unknown');
  });

  it('says where it cannot run and what it needs', () => {
    const model = faceModel(catalog);
    expect(faceNeed(model, device(1))).toEqual({
      where: 'this Mac',
      need: 'about 3.4 GB of memory',
    });
    expect(faceNeed(model, device(1, 'cuda'))).toEqual({
      where: 'this device',
      need: 'about 3.4 GB of graphics memory',
    });
  });

  it('names the detector the step fetches at its first job', () => {
    expect(faceDetectors()).toEqual([
      { id: 'face_landmarker_bundle', name: 'Face Landmarker bundle', size_bytes: 3_758_596 },
    ]);
    expect(faceDetectors([])).toEqual([]);
  });

  it('is blocked where it is too heavy, before the HDR reason', () => {
    const heavy = 'Not available on this Mac: Faces needs about 3.4 GB of memory.';
    expect(finishBlock({ id: 'faces' }, context({ faceHeavy: heavy }))).toBe(heavy);
    expect(
      finishBlock({ id: 'faces' }, context({ media: 'video', hdrSource: true, faceHeavy: heavy })),
    ).toBe(heavy);
  });

  it('Finish tip gains the Text value sentence only with text_mask', () => {
    expect(finishTip('image', ['text'], false)).not.toContain('Its value shows the lines');
    expect(finishTip('image', ['text'], true)).toContain(
      'Its value shows the lines found on the open photo and lets you add or take out text.',
    );
  });

  it('textValue and textValueTitle reflect strokes and queue counts', () => {
    expect(textValue(0)).toBe('Check…');
    expect(textValue(2)).toBe('Edited');
    expect(textValueTitle({ marks: 0, marked: 0, photos: 1, open: true })).toBe(
      'See the text LocalSR finds on this photo, and correct it',
    );
    expect(textValueTitle({ marks: 1, marked: 1, photos: 1, open: true })).toBe(
      'You corrected the text on this photo. Click to change it.',
    );
    expect(textValueTitle({ marks: 0, marked: 1, photos: 3, open: true })).toBe(
      'See the text LocalSR finds on this photo, and correct it. 1 of 3 photos has marks.',
    );
  });

  it('faceModel skips a coming-soon face model entry', () => {
    const models = demoSnapshot().catalog.models;
    const face = faceModel(models);
    expect(face).toBeDefined();
    const masked = models.map((model) =>
      model.model_id === face!.model_id
        ? { ...model, availability: 'coming_soon' as const }
        : model,
    );
    expect(faceModel(masked)).toBeUndefined();
  });

  it('excludes Faces on 2 GB and 3 GB GPUs and admits it on 4 GB GPUs', () => {
    const model = faceModel(catalog);
    expect(model?.vram_estimate_mb).toBe(3200);
    expect(faceFit(model, device(2 * 1024 ** 3, 'cuda'))).toBe('too_heavy');
    expect(faceFit(model, device(3 * 1024 ** 3, 'cuda'))).toBe('too_heavy');
    expect(faceFit(model, device(4 * 1024 ** 3, 'cuda'))).toBe('runs');
  });
});
