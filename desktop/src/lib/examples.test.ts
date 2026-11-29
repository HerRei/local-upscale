import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import type { CatalogModel } from './types';
import { EXAMPLES, exampleCaption, exampleChoice, type ModelExampleEntry } from './examples';

const DIR = join(process.cwd(), 'src/assets/examples');
// scripts/make_model_examples.py makes the pictures and holds them to the same budget.
const OUTPUT = JSON.parse(
  readFileSync(join(process.cwd(), '../scripts/model_examples/recipes.json'), 'utf8'),
).output as { budget_bytes: number; max_file_bytes: number };

function pictures(example: ModelExampleEntry): [string, number, number][] {
  const pairs = [example, ...(example.whole ? [example.whole] : [])];
  return pairs.flatMap((pair) => [
    [pair.before, pair.width, pair.height] as [string, number, number],
    [pair.after, pair.width, pair.height] as [string, number, number],
  ]);
}

/** Width and height from a lossy (VP8) or extended (VP8X, with alpha) WebP header. */
function webpSize(bytes: Buffer): [number, number] {
  const chunk = bytes.toString('ascii', 12, 16);
  if (chunk === 'VP8 ') return [bytes.readUInt16LE(26) & 0x3fff, bytes.readUInt16LE(28) & 0x3fff];
  if (chunk === 'VP8X') return [bytes.readUIntLE(24, 3) + 1, bytes.readUIntLE(27, 3) + 1];
  throw new Error(`unexpected WebP chunk ${chunk}`);
}

describe('example pictures', () => {
  const files = readdirSync(DIR).filter((name) => name.endsWith('.webp'));

  it('stay within the budget of the example generator', () => {
    const total = files.reduce((sum, name) => sum + statSync(join(DIR, name)).size, 0);
    expect(total).toBeLessThanOrEqual(OUTPUT.budget_bytes);
    for (const name of files) {
      expect(statSync(join(DIR, name)).size).toBeLessThanOrEqual(OUTPUT.max_file_bytes);
    }
  });

  it('are exactly the files the manifest names', () => {
    const named = new Set(EXAMPLES.flatMap((example) => pictures(example).map(([name]) => name)));
    expect([...named].sort()).toEqual([...files].sort());
  });

  it('are WebP files of the size the manifest gives', () => {
    for (const example of EXAMPLES) {
      for (const [name, width, height] of pictures(example)) {
        const bytes = readFileSync(join(DIR, name));
        expect(bytes.toString('ascii', 0, 4)).toBe('RIFF');
        expect(bytes.toString('ascii', 8, 12)).toBe('WEBP');
        expect(webpSize(bytes)).toEqual([width, height]);
      }
    }
  });

  it('record a real source and how each picture was made', () => {
    for (const example of EXAMPLES) {
      expect(example.source.url).toMatch(/^https:\/\//);
      expect(example.source.title).not.toMatch(/placeholder/i);
      expect(example.source.author.trim()).not.toBe('');
      expect(example.source.licence.trim()).not.toBe('');
      expect(example.made.settings).not.toMatch(/placeholder/i);
      expect(example.made.app).toBe('0.7.0');
    }
  });

  it('give one example per model', () => {
    const ids = EXAMPLES.map((example) => example.model_id);
    expect(new Set(ids).size).toBe(ids.length);
  });
});

describe('example captions', () => {
  const noise = EXAMPLES.find((example) => example.kind === 'fix' && example.fix === 'noise')!;
  const models = [
    { model_id: noise.model_id, name: 'Maker', display_name: 'Maker', native_scale: 1 },
  ] as CatalogModel[];

  it('name a fix model without its own example after the model that made the fix', () => {
    const other = {
      model_id: 'not_in_the_examples',
      name: 'Other',
      native_scale: 1,
      purposes: ['denoise'],
      fixes: ['noise'],
    } as unknown as CatalogModel;
    const choice = exampleChoice(other)!;
    expect(choice.borrowed).toBe(true);
    expect(exampleCaption(choice, models)).toBe('Example of the Noise fix, made with Maker');
  });

  it('name each kind in a word or two', () => {
    const caption = (example: Partial<ModelExampleEntry>) =>
      exampleCaption(
        { example: { ...noise, ...example } as ModelExampleEntry, borrowed: false },
        models,
      );
    expect(caption({})).toBe('Example · Noise');
    expect(caption({ kind: 'face', fix: undefined })).toBe('Example · Faces');
    expect(caption({ kind: 'step', fix: undefined, step: 'remove_background' })).toBe(
      'Example · Remove background',
    );
    expect(caption({ kind: 'upscale', fix: undefined, model_id: 'unknown' })).toBe('Example · 4×');
    expect(caption({ kind: 'video', fix: undefined })).toBe('Example · one video frame');
    expect(
      caption({ kind: 'edit', fix: undefined, made: { ...noise.made, prompt_title: 'Colour' } }),
    ).toBe('Example · “Colour” prompt');
  });
});
