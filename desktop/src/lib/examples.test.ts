import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import { dereflectModels } from './dereflect';
import { WORKFLOWS } from './workflows';
import type { CatalogModel } from './types';
import {
  EXAMPLES,
  exampleCaption,
  exampleChoice,
  exampleForModel,
  examplePartner,
  sharedCount,
  subjectOfCatalog,
  subjectOfEdit,
  subjectOfVideo,
  type ExampleSubject,
  type ModelExampleEntry,
} from './examples';

const DIR = join(process.cwd(), 'src/assets/examples');
// scripts/make_model_examples.py makes the pictures and holds them to the same budget.
const OUTPUT = JSON.parse(
  readFileSync(join(process.cwd(), '../scripts/model_examples/recipes.json'), 'utf8'),
).output as { budget_bytes: number; max_file_bytes: number };

// The releases whose engine made the pictures: 0.7.0 made the first set, and make_model_examples.py
// writes the running engine's version (without -beta). A picture from a contributor's or a patch
// build must not claim a release that cannot make it (FlashVSR+ said 0.7.4, which has no FlashVSR+).
const RELEASE = (
  JSON.parse(readFileSync(join(process.cwd(), 'package.json'), 'utf8')) as { version: string }
).version.split('-')[0];
const MADE_BY = ['0.7.0', '0.8.0', '0.8.1', RELEASE];

function pictures(example: ModelExampleEntry): [string, number, number][] {
  const pairs = [example, ...(example.whole ? [example.whole] : [])];
  return [
    ...pairs.flatMap((pair) => [
      [pair.before, pair.width, pair.height] as [string, number, number],
      [pair.after, pair.width, pair.height] as [string, number, number],
    ]),
    ...(example.variants?.map(
      (variant) => [variant.after, example.width, example.height] as [string, number, number],
    ) ?? []),
  ];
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
      expect(MADE_BY, `${example.id}: made.app`).toContain(example.made.app);
    }
  });

  it('give one example per model', () => {
    const ids = EXAMPLES.map((example) => example.model_id);
    expect(new Set(ids).size).toBe(ids.length);
  });
  it('includes a Colour edit example for FLUX.3 Image Klein on the same source as FLUX.2 klein', () => {
    const flux2 = exampleForModel('flux2_klein_4b_q4_0')!;
    const flux3 = exampleForModel('flux3_image_klein_q4_k_m');
    expect(flux3).toBeDefined();
    expect(flux3!.before).toBe(flux2.before);
    expect(flux3!.width).toBe(flux2.width);
    expect(flux3!.height).toBe(flux2.height);
    expect(flux3!.source.id).toBe(flux2.source.id);

    const editPool = demoSnapshot().edit.models.map((item) => subjectOfEdit(item));
    const q8 = editPool.find((item) => item.model_id === 'flux3_image_klein_q8_0')!;
    expect(exampleChoice(q8, editPool)).toMatchObject({
      borrowed: true,
      via: 'family',
      example: { model_id: 'flux3_image_klein_q4_k_m' },
    });
  });

  it('labels every FLUX.3 Image Klein example as AI-edited', () => {
    const flux3 = EXAMPLES.filter((example) => example.model_id.startsWith('flux3_image_klein_'));
    expect(flux3.length).toBeGreaterThan(0);
    for (const example of flux3) {
      expect(example.alt).toMatch(/^AI-edited example:/);
      expect(example.made.settings).toMatch(/ · AI-edited$/);
    }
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
    const choice = exampleChoice(subjectOfCatalog(other))!;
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

  it('the Old scan caption says 2×', () => {
    const oldScan = WORKFLOWS.find((workflow) => workflow.id === 'workflow.old-scan')!;
    const example = exampleForModel(oldScan.example)!;
    const catalogModels = demoSnapshot().catalog.models;
    expect(
      exampleCaption({ example, borrowed: false }, catalogModels, { scale: oldScan.output_scale }),
    ).toBe('Example · 2×');
    expect(exampleCaption({ example, borrowed: false }, catalogModels)).toBe('Example · 4×');
  });
});

describe('examples for any model', () => {
  const subject = (patch: Partial<ExampleSubject>): ExampleSubject => ({
    model_id: 'x',
    family: '',
    variant: '',
    tag: '',
    download: 0,
    label: 'X',
    fixes: [],
    ...patch,
  });
  const hatS = subject({
    model_id: 'hat_s_x4',
    family: 'hat',
    variant: 'Small',
    download: 81,
    label: 'Small',
  });
  const hatL = subject({
    model_id: 'hat_l_x4_imagenet',
    family: 'hat',
    variant: 'Large',
    download: 166,
    label: 'Large',
  });
  const pool = [hatS, hatL];

  it('keep the family of every model that has sizes in the manifest', () => {
    expect(exampleForModel('hat_s_x4')?.before).toBe(exampleForModel('hat_l_x4_imagenet')?.before);
  });

  it('name the partner of HAT-S and HAT-L, each the other', () => {
    expect(examplePartner(hatS, pool)).toMatchObject({
      example: exampleForModel('hat_l_x4_imagenet'),
      ownLabel: 'Small',
      label: 'Large',
    });
    expect(examplePartner(hatL, pool)).toMatchObject({
      example: exampleForModel('hat_s_x4'),
      ownLabel: 'Large',
      label: 'Small',
    });
  });

  it('give no partner to a model without a family or with one size', () => {
    expect(examplePartner({ ...hatS, family: '' }, pool)).toBeUndefined();
    expect(examplePartner(hatS, [hatS])).toBeUndefined();
  });

  it('give no partner when the other size was made from another picture', () => {
    const other = { ...exampleForModel('hat_l_x4_imagenet')! };
    expect(other.before).toBeTruthy();
    // Two members whose examples differ: the art models share a family here on purpose.
    const art = subject({ model_id: 'esrgan_hfa2k_x4', family: 'mixed', variant: 'Small' });
    const photo = subject({ model_id: 'hat_l_x4_imagenet', family: 'mixed', variant: 'Large' });
    expect(examplePartner(art, [art, photo])).toBeUndefined();
  });

  it('use the technical tag when two sizes carry one name', () => {
    const a = { ...hatS, variant: 'Compact', tag: 'Q2_K' };
    const b = { ...hatL, variant: 'Compact', tag: 'Q3_K_S' };
    expect(examplePartner(a, [a, b])).toMatchObject({ ownLabel: 'Q2_K', label: 'Q3_K_S' });
  });

  it('flip a speed add-on against the model it was made with', () => {
    const base = exampleForModel('hat_s_x4')!;
    const lightning: ModelExampleEntry = {
      ...base,
      id: 'lightning',
      model_id: 'lightning',
      made: { ...base.made, base_model_id: 'full' },
    };
    const full: ModelExampleEntry = { ...base, id: 'full', model_id: 'full' };
    const addon = subject({ model_id: 'lightning', steps: 4 });
    const model = subject({ model_id: 'full', steps: 40 });
    expect(examplePartner(addon, [addon, model], [lightning, full])).toMatchObject({
      example: full,
      ownLabel: '4 steps',
      label: '40 steps',
    });
    // The model it was made with does not flip back: only the add-on names its base.
    expect(examplePartner(model, [addon, model], [lightning, full])).toBeUndefined();
    // An edit model whose manifest entry repeats its own id as base_model_id compares family sizes,
    // never "40 steps" against "40 steps".
    const editSizes = demoSnapshot().edit.models.map((item) => subjectOfEdit(item));
    const q4 = editSizes.find((item) => item.model_id === 'qwen_edit_2511_q4_k_m')!;
    const q4Partner = examplePartner(q4, editSizes);
    expect(q4Partner).toBeDefined();
    expect(q4Partner!.ownLabel).not.toBe(q4Partner!.label);
    expect(q4Partner!.ownLabel).toBe('Balanced');
    // Kandinsky ImageSR 2.0 exposes Faithful / Balanced / Creative creativity variants.
    const kandinsky = exampleForModel('kandinsky_imagesr_2_q8')!;
    expect(kandinsky.variants?.map((item) => item.label)).toEqual([
      'Faithful',
      'Balanced',
      'Creative',
    ]);
    // A base on another picture is no partner.
    const other = { ...full, before: 'other-before.webp' };
    expect(examplePartner(addon, [addon, model], [lightning, other])).toBeUndefined();
  });

  it('borrow the nearest size of the family when a size has no picture', () => {
    const q2 = subject({
      model_id: 'no_example_q2',
      family: 'hat',
      variant: 'Compact',
      download: 90,
    });
    const choice = exampleChoice(q2, pool)!;
    expect(choice.borrowed).toBe(true);
    expect(choice.example.model_id).toBe('hat_s_x4');
    expect(exampleCaption(choice, [])).toBe('Example made with Small');
    const far = { ...q2, download: 500 };
    expect(exampleChoice(far, pool)!.example.model_id).toBe('hat_l_x4_imagenet');
    expect(examplePartner(q2, pool)).toBeUndefined();
  });

  it('show nothing for a model with no picture of its own, its family or its fix', () => {
    expect(
      exampleChoice(subject({ model_id: 'no_example', family: 'nothing' }), pool),
    ).toBeUndefined();
  });

  it('count the other models that use the same before picture', () => {
    expect(sharedCount(exampleForModel('hat_s_x4')!)).toBeGreaterThan(5);
    expect(sharedCount(exampleForModel('birefnet_general')!)).toBe(0);
  });

  it('build subjects for video and editing models', () => {
    expect(
      subjectOfVideo({
        model_id: 'v',
        name: 'V',
        family: 'f',
        variant: 'Compact',
        total_size_bytes: 5,
      } as never),
    ).toMatchObject({ family: 'f', variant: 'Compact', download: 5, label: 'Compact' });
    const edit = subjectOfEdit({
      model_id: 'e',
      family: 'qwen',
      quantization: 'Q4_K_M',
      total_size_bytes: 9,
      default_steps: 40,
    } as never);
    expect(edit).toMatchObject({
      variant: 'Balanced',
      tag: 'Q4_K_M',
      label: 'Balanced · Q4_K_M',
      steps: 40,
    });
    expect(
      subjectOfEdit({
        model_id: 'a',
        family: 'qwen',
        quantization: 'Q4_K_M',
        kind: 'speed_addon',
        default_steps: 4,
      } as never).family,
    ).toBe('');
  });

  it('name Reflections sizes as the library lists them, not as edit quantizations', () => {
    const sizes = dereflectModels(demoSnapshot().edit);
    const [small, medium, large] = sizes.map((model) => subjectOfEdit(model, sizes));
    expect([small, medium, large].map((entry) => entry.variant)).toEqual([
      'Small',
      'Medium',
      'Large',
    ]);
    expect(large.label).toBe('Large \u00b7 Q4');
    const pool = [small, medium, large];
    // The largest flips to the smallest, the others to the largest: no quantization names.
    expect(examplePartner(large, pool)).toMatchObject({ ownLabel: 'Large', label: 'Small' });
    expect(examplePartner(small, pool)).toMatchObject({ ownLabel: 'Small', label: 'Large' });
    // A real edit model keeps its quantization names.
    expect(
      subjectOfEdit({ model_id: 'e', quantization: 'Q4_K_M', kind: 'edit_bundle' } as never, sizes)
        .variant,
    ).toBe('Balanced');
    // A borrowed picture names the Reflections size that made it.
    const withoutMedium = EXAMPLES.filter((example) => example.model_id !== medium.model_id);
    expect(exampleChoice(medium, pool, withoutMedium)).toMatchObject({
      borrowed: true,
      via: 'family',
      maker: 'Small \u00b7 Q2',
    });
  });
});
