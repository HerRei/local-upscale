import fs from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import { translate } from './i18n';
import {
  allReady,
  describeTarget,
  firstTarget,
  formatLimitFact,
  formatLimitSentence,
  formatOptionLimit,
  resultFormatWarning,
  formatMaxEdge,
  MAX_EDGE,
  parseTargetField,
  planTarget,
  recalledPixels,
  resultEdge,
  scaleFormatProblem,
  targetDimensions,
  targetResult,
  sizeNumber,
  targetBox,
  targetLabel,
  targetNameSuffix,
  targetOnlyResizes,
  targetProblem,
  targetScaleUsed,
  targetSizeProblemFor,
  type TargetBox,
} from './targetSize';
import type { MediaItem, TargetSizeSetting } from './types';

interface Case {
  id: string;
  box: TargetBox;
  source: [number, number];
  size?: [number, number];
  mode?: 'resample' | 'model';
  model_scale?: number;
  error?: boolean;
}

// The fixture the engine (Python) and the host (Rust) assert too.
const FIXTURE = JSON.parse(
  fs.readFileSync(
    path.resolve(__dirname, '../../../tests/fixtures/target-size-cases.json'),
    'utf8',
  ),
) as { resolve: Case[] };

const longEdge = (pixels: number): TargetSizeSetting => ({ kind: 'long_edge', pixels });
const print = (
  width: number,
  height: number,
  unit: 'cm' | 'in',
  ppi: number | null,
): TargetSizeSetting => ({ kind: 'print', width, height, unit, ppi });

describe('a box resolves to the shared fixture sizes', () => {
  expect(FIXTURE.resolve.length).toBeGreaterThanOrEqual(20);
  for (const entry of FIXTURE.resolve) {
    it(entry.id, () => {
      const plan = planTarget(entry.box, entry.source[0], entry.source[1]);
      if (entry.error) {
        expect(typeof plan).toBe('string');
        return;
      }
      if (typeof plan === 'string') throw new Error(plan);
      expect([plan.width, plan.height]).toEqual(entry.size);
      expect(plan.resampleOnly ? 'resample' : 'model').toBe(entry.mode);
      expect(plan.modelScale).toBe(entry.model_scale);
    });
  }
});

describe('targetBox', () => {
  it('makes the three pixel boxes', () => {
    expect(targetBox(longEdge(3000))).toEqual({ max_width: 3000, max_height: 3000 });
    expect(targetBox({ kind: 'width', pixels: 3000 })).toEqual({
      max_width: 3000,
      max_height: null,
    });
    expect(targetBox({ kind: 'height', pixels: 2000 })).toEqual({
      max_width: null,
      max_height: 2000,
    });
  });

  it('turns a print size into pixels at its PPI and follows the photo', () => {
    expect(targetBox(print(30, 20, 'cm', 300))).toEqual({
      max_width: 3543,
      max_height: 2362,
      match_orientation: true,
    });
    expect(targetBox(print(10, 8, 'in', 300))).toEqual({
      max_width: 3000,
      max_height: 2400,
      match_orientation: true,
    });
    const box = targetBox(print(30, 20, 'cm', 300));
    if (typeof box === 'string') throw new Error(box);
    const plan = planTarget(box, 4000, 6000);
    if (typeof plan === 'string') throw new Error(plan);
    expect([plan.width, plan.height]).toEqual([2362, 3543]);
  });

  it('refuses what cannot be made, with a reason', () => {
    for (const bad of [
      longEdge(0),
      longEdge(MAX_EDGE + 1),
      longEdge(1.5),
      { kind: 'diagonal', pixels: 100 } as unknown as TargetSizeSetting,
      print(30, 20, 'cm', null),
      print(30, 20, 'cm', 0),
      print(30, 20, 'cm', 2401),
      print(30, 20, 'mm' as 'cm', 300),
      print(0, 20, 'cm', 300),
      print(Number.NaN, 20, 'cm', 300),
      print(-3, 20, 'cm', 300),
      print(1000, 20, 'in', 300),
      { ...longEdge(3000), ppi: 0 },
    ]) {
      expect(typeof targetBox(bad), JSON.stringify(bad)).toBe('string');
    }
    expect(typeof targetBox({ ...longEdge(3000), ppi: 300 })).toBe('object');
  });
});

describe('the words for a target', () => {
  it('describes the setting and names the file', () => {
    expect(describeTarget(longEdge(3000))).toBe('3000 px');
    expect(describeTarget({ kind: 'width', pixels: 3000 })).toBe('3000 px wide');
    expect(describeTarget({ kind: 'height', pixels: 2000 })).toBe('2000 px high');
    expect(describeTarget(print(20, 30.5, 'cm', 300))).toBe('20 × 30.5 cm at 300 PPI');
    expect(targetNameSuffix(longEdge(3000))).toBe('_3000px');
    expect(targetNameSuffix({ kind: 'width', pixels: 3000 })).toBe('_w3000px');
    expect(targetNameSuffix({ kind: 'height', pixels: 2000 })).toBe('_h2000px');
    expect(targetNameSuffix(print(20, 30, 'cm', 300))).toBe('_20x30cm');
    expect(targetNameSuffix(print(8, 10, 'in', 300))).toBe('_8x10in');
    expect(sizeNumber(20)).toBe('20');
    expect(sizeNumber(20.5)).toBe('20.5');
    expect(sizeNumber(3.2)).toBe('3.2');
  });

  it('shows the scale one photo gets, or the target alone', () => {
    expect(targetLabel(longEdge(3000))).toBe('Upscale to 3000 px');
    expect(targetLabel(longEdge(3000), [[1000, 667]])).toBe('Upscale ×3 to 3000 × 2001 px');
    expect(targetLabel(longEdge(3000), [[1000, 750]])).toBe('Upscale ×3 to 3000 × 2250 px');
    expect(targetLabel(longEdge(3200), [[1000, 750]])).toBe('Upscale ×3.2 to 3200 × 2400 px');
    expect(targetLabel(longEdge(3000), [[4000, 3000]])).toBe('Resize to 3000 × 2250 px');
    // Several photos have several scales: the row names the target only.
    expect(
      targetLabel(longEdge(3000), [
        [1000, 750],
        [4000, 3000],
      ]),
    ).toBe('Upscale to 3000 px');
    // A target that cannot be made for the photo falls back to the words.
    expect(targetLabel(longEdge(3000), [[100, 100]])).toBe('Upscale to 3000 px');
  });

  it('names a small enlargement a resize: no model runs under 5 % more', () => {
    expect(targetLabel(longEdge(4001), [[4000, 3000]])).toBe('Resize to 4001 × 3001 px');
    expect(targetLabel(longEdge(4199), [[4000, 3000]])).toBe('Resize to 4199 × 3149 px');
    expect(targetLabel(longEdge(4200), [[4000, 3000]])).toBe('Upscale ×1.05 to 4200 × 3150 px');
    expect(targetOnlyResizes(longEdge(4199), [[4000, 3000]])).toBe(true);
    expect(targetOnlyResizes(longEdge(4200), [[4000, 3000]])).toBe(false);
    const box = targetBox(longEdge(4100));
    if (typeof box === 'string') throw new Error(box);
    const plan = planTarget(box, 4000, 3000);
    if (typeof plan === 'string') throw new Error(plan);
    expect(targetScaleUsed(plan, 4)).toEqual({ enlargedBy: 1, resize: 'up' });
  });

  it('needs no model only when no photo is enlarged', () => {
    expect(targetOnlyResizes(longEdge(3000), [[4000, 3000]])).toBe(true);
    expect(targetOnlyResizes(longEdge(4000), [[4000, 3000]])).toBe(true);
    expect(
      targetOnlyResizes(longEdge(3000), [
        [4000, 3000],
        [1000, 750],
      ]),
    ).toBe(false);
    expect(targetOnlyResizes(longEdge(3000), [])).toBe(false);
    expect(targetOnlyResizes(longEdge(0), [[4000, 3000]])).toBe(false);
  });

  it('says what the model does and what the resize does after it', () => {
    const plan = (width: number, height: number, pixels: number) => {
      const box = targetBox(longEdge(pixels));
      if (typeof box === 'string') throw new Error(box);
      const result = planTarget(box, width, height);
      if (typeof result === 'string') throw new Error(result);
      return result;
    };
    // x3 from a x4 model is resized down; from a x2 model, up; x4 from x4 needs no resize.
    expect(targetScaleUsed(plan(1000, 750, 3000), 4)).toEqual({ enlargedBy: 4, resize: 'down' });
    expect(targetScaleUsed(plan(1000, 750, 3000), 2)).toEqual({ enlargedBy: 2, resize: 'up' });
    expect(targetScaleUsed(plan(1000, 750, 4000), 4)).toEqual({ enlargedBy: 4, resize: 'none' });
    expect(targetScaleUsed(plan(4000, 3000, 1000), 4)).toEqual({ enlargedBy: 1, resize: 'down' });
  });
});

describe('the limit of an output format', () => {
  it('WebP 16383, JPEG 65500, PNG 65535', () => {
    expect(formatMaxEdge('webp')).toBe(16_383);
    expect(formatMaxEdge('jpg')).toBe(65_500);
    expect(formatMaxEdge('jpeg')).toBe(65_500);
    expect(formatMaxEdge('JPG')).toBe(65_500);
    for (const other of ['png', 'tif', 'heic', 'dng']) expect(formatMaxEdge(other)).toBe(MAX_EDGE);
  });

  it('says the limit with the format name', () => {
    expect(formatLimitSentence('webp')).toBe(
      'A WebP image holds at most 16383 pixels on a side. Choose a smaller size or another format.',
    );
    expect(formatLimitSentence('jpg')).toBe(
      'A JPEG image holds at most 65500 pixels on a side. Choose a smaller size or another format.',
    );
  });

  it('a long edge of 20000 is a problem for WebP and none for PNG', () => {
    expect(targetProblem(longEdge(20_000), 'webp')).toBe(formatLimitSentence('webp'));
    expect(targetProblem(longEdge(20_000), 'png')).toBeNull();
    expect(targetProblem(longEdge(16_383), 'webp')).toBeNull();
    expect(targetProblem({ kind: 'width', pixels: 65_500 }, 'jpg')).toBeNull();
    expect(targetProblem({ kind: 'height', pixels: 65_535 }, 'jpg')).toBe(
      formatLimitSentence('jpg'),
    );
  });

  it('a print size is never a format problem without a photo', () => {
    const sheet = print(100, 150, 'cm', 300);
    expect(targetProblem(sheet, 'webp')).toBeNull();
    // With a photo it is the sheet the photo is fitted into: 100 x 150 cm at 300 PPI is 11811 x 17717 px.
    expect(targetProblem(sheet, 'webp', [4000, 6000])).toBe(formatLimitSentence('webp'));
    expect(targetProblem(sheet, 'png', [4000, 6000])).toBeNull();
    expect(targetProblem(print(20, 30, 'cm', 300), 'webp', [4000, 6000])).toBeNull();
  });

  it("gives the box's own reason first, as it is", () => {
    expect(targetProblem(longEdge(0), 'webp')).toBe(targetBox(longEdge(0)));
    expect(targetProblem(print(20, 30, 'cm', null), 'png')).toBe(
      'A print size needs a PPI from 1 to 2400.',
    );
    expect(targetProblem(longEdge(70_000), 'png')).toBe(
      `The size must be from 1 to ${MAX_EDGE} pixels.`,
    );
  });

  it("with a photo, gives the photo's own reason when the size is too large for it", () => {
    expect(targetProblem(longEdge(60_000), 'png', [2000, 1000])).toBe(
      planTarget({ max_width: 60_000, max_height: 60_000 }, 2000, 1000),
    );
  });

  it('checks the aspect-scaled other axis of width and height against WebP and JPEG limits', () => {
    expect(targetProblem({ kind: 'height', pixels: 10_000 }, 'webp', [3000, 1500])).toBe(
      'A WebP image holds at most 16383 pixels on a side, and this one would be 20000 × 10000 px. Choose a smaller size or another format.',
    );
    expect(targetProblem({ kind: 'height', pixels: 10_000 }, 'png', [3000, 1500])).toBeNull();
    expect(targetProblem({ kind: 'width', pixels: 10_000 }, 'jpg', [1000, 6552])).toBe(
      'A JPEG image holds at most 65500 pixels on a side, and this one would be 10000 × 65520 px. Choose a smaller size or another format.',
    );
    expect(
      resultFormatWarning(
        {
          output_scale: 4,
          task: 'upscale',
          target_size: { kind: 'height', pixels: 10_000 },
        },
        'webp',
        [3000, 1500],
      ),
    ).toBe(
      '10000 px high makes this photo 20000 px wide. A WebP image holds at most 16383 pixels on a side.',
    );
  });
});

describe('the result of a factor', () => {
  it('4× of 6000 × 4000 is 24000', () => {
    expect(resultEdge({ output_scale: 4 }, 6000, 4000)).toBe(24_000);
    expect(resultEdge({ output_scale: 2 }, 4000, 6000)).toBe(12_000);
    expect(resultEdge({ output_scale: 4 }, 6000, 4000, true)).toBe(6000);
  });

  it('follows a target size when one is set', () => {
    expect(resultEdge({ output_scale: 4, target_size: longEdge(3000) }, 6000, 4000)).toBe(3000);
    expect(resultEdge({ output_scale: 4, target_size: print(20, 30, 'cm', 300) }, 4000, 6000)).toBe(
      3543,
    );
    // A target that makes no box leaves the factor's result.
    expect(resultEdge({ output_scale: 3, target_size: longEdge(0) }, 1000, 500)).toBe(3000);
  });
});

describe('a number typed in a size field', () => {
  it('accepts 3000 and 20.5', () => {
    expect(parseTargetField('3000')).toBe(3000);
    expect(parseTargetField(' 20.5 ')).toBe(20.5);
    expect(parseTargetField('20,5')).toBe(20.5);
    expect(parseTargetField('0.25')).toBe(0.25);
  });

  it('refuses 0, 1e9 and text', () => {
    for (const text of ['0', '1e9', '1000000000', 'abc', '', ' ', '12px', '-5', '1.234', '1..2']) {
      expect(parseTargetField(text)).toBeNull();
    }
  });
});

describe('the first Custom size and the Result head', () => {
  it('writes the long edge the head shows, within what the format stores, and remembers it', () => {
    expect(firstTarget(6400, 'png')).toEqual({ kind: 'long_edge', pixels: 6400 });
    expect(recalledPixels()).toBe(6400);
    expect(firstTarget(24_000, 'webp')).toEqual({ kind: 'long_edge', pixels: 16_383 });
    expect(firstTarget(80_000, 'png')).toEqual({ kind: 'long_edge', pixels: MAX_EDGE });
    // No photo: 4000.
    expect(firstTarget(0, 'png')).toEqual({ kind: 'long_edge', pixels: 4000 });
  });

  it('the head reads 3000 × 2000 for one photo and the setting for none or several', () => {
    expect(targetResult(longEdge(3000), [[6000, 4000]])).toBe('3000 × 2000');
    expect(targetResult(longEdge(3000), [])).toBe('3000 px');
    expect(
      targetResult(longEdge(3000), [
        [6000, 4000],
        [100, 100],
      ]),
    ).toBe('3000 px');
    expect(targetResult({ kind: 'width', pixels: 3000 }, [])).toBe('3000 px wide');
    expect(targetResult(print(20, 30, 'cm', 300), [])).toBe('20 × 30 cm at 300 PPI');
    // A size this photo cannot have falls back to the setting.
    expect(targetResult(longEdge(60_000), [[2000, 1000]])).toBe('60000 px');
  });
});

describe('what a format limit says about the result of a photo', () => {
  it('names the limit as a fact and as a sentence with the way out', () => {
    expect(formatLimitFact('webp')).toBe('A WebP image holds at most 16383 pixels on a side.');
    expect(formatLimitSentence('webp')).toBe(
      `${formatLimitFact('webp')} Choose a smaller size or another format.`,
    );
  });

  it('4× of a 6000 px photo with WebP is a foot line, and PNG is none', () => {
    expect(resultFormatWarning({ output_scale: 4, task: 'upscale' }, 'webp', [6000, 4000])).toBe(
      '4× makes this photo 24000 px wide. A WebP image holds at most 16383 pixels on a side.',
    );
    expect(resultFormatWarning({ output_scale: 4, task: 'upscale' }, 'png', [6000, 4000])).toBe('');
    expect(resultFormatWarning({ output_scale: 2, task: 'upscale' }, 'webp', [6000, 4000])).toBe(
      '',
    );
  });

  it('says tall for a portrait photo', () => {
    expect(resultFormatWarning({ output_scale: 4, task: 'upscale' }, 'webp', [4000, 6000])).toBe(
      '4× makes this photo 24000 px tall. A WebP image holds at most 16383 pixels on a side.',
    );
  });

  it('names a print size, and leaves a size in pixels to the popover', () => {
    const sheet = print(100, 150, 'cm', 300);
    expect(
      resultFormatWarning(
        { output_scale: 4, task: 'upscale', target_size: sheet },
        'webp',
        [4000, 6000],
      ),
    ).toBe(
      'The print size makes this photo 17717 px tall. A WebP image holds at most 16383 pixels on a side.',
    );
    expect(
      resultFormatWarning(
        { output_scale: 4, task: 'upscale', target_size: longEdge(20_000) },
        'webp',
        [4000, 6000],
      ),
    ).toBe('');
  });

  it('says nothing without a photo, at Same size or outside Upscale', () => {
    expect(resultFormatWarning({ output_scale: 4, task: 'upscale' }, 'webp', undefined)).toBe('');
    expect(resultFormatWarning({ output_scale: 1, task: 'denoise' }, 'webp', [30_000, 100])).toBe(
      '',
    );
    expect(resultFormatWarning({ output_scale: 4, task: 'edit' }, 'webp', [6000, 4000])).toBe('');
  });

  it('a Format option that cannot store the edge reads up to its limit', () => {
    expect(formatOptionLimit('webp', 24_000)).toBe('up to 16383 px');
    expect(formatOptionLimit('jpg', 70_000)).toBe('up to 65500 px');
    expect(formatOptionLimit('webp', 16_383)).toBeNull();
    expect(formatOptionLimit('png', 60_000)).toBeNull();
    expect(formatOptionLimit('webp', 0)).toBeNull();
  });

  it('refuses a native scale past the pixel limit, as a target size does (R1-08)', () => {
    expect(scaleFormatProblem(4, 'png', [12_000, 8400])).toBe(
      'A 12000 × 8400 px photo enlarged to 48000 × 33600 px is larger than LocalSR can write.',
    );
    expect(scaleFormatProblem(2, 'png', [12_000, 8400])).toBeNull();
  });

  it('checks native scale against format limits and formats target dimensions', () => {
    expect(scaleFormatProblem(4, 'webp', [6000, 4000])).toBe(
      'A WebP image holds at most 16383 pixels on a side, and this one would be 24000 × 16000 px. Choose a smaller size or another format.',
    );
    expect(scaleFormatProblem(4, 'webp', [6000, 4000], 'big.png')).toBe(
      'A WebP image holds at most 16383 pixels on a side, and big.png would be 24000 × 16000 px. Choose a smaller size or another format.',
    );
    expect(scaleFormatProblem(2, 'webp', [6000, 4000])).toBeNull();
    expect(scaleFormatProblem(4, 'png', [6000, 4000])).toBeNull();

    expect(targetDimensions(longEdge(12_000), 6000, 4000)).toBe('12000 × 8000 · 2×');
    expect(targetDimensions(longEdge(3000), 6000, 4000)).toBe('3000 × 2000 · resize');
    expect(targetDimensions(longEdge(6000), 6000, 4000)).toBe('6000 × 4000 · original size');
    expect(targetDimensions(print(20, 30, 'cm', 300), 6000, 4000)).toBe('3543 × 2362 · resize');
  });
});

const queuePhoto: MediaItem = {
  id: 'photo',
  path: '/photo.png',
  name: 'photo.png',
  kind: 'image',
  width: 5000,
  height: 1000,
  frame_count: 1,
  fps: 0,
  duration_seconds: 0,
  preview_data_url: '',
  probe_status: 'ready',
  error: '',
  selected: false,
};

it('requires a nonempty queue with every probe ready', () => {
  expect(allReady([])).toBe(false);
  expect(allReady([queuePhoto])).toBe(true);
  expect(allReady([queuePhoto, { ...queuePhoto, probe_status: 'pending' }])).toBe(false);
});

it('reports native size limits per photo and gives a target draft error precedence', () => {
  const items: MediaItem[] = [
    { ...queuePhoto, kind: 'video' },
    queuePhoto,
    {
      ...queuePhoto,
      id: 'second',
      name: 'second.png',
      width: 100,
    },
  ];
  expect(targetSizeProblemFor(null, 'draft error', 'webp', items, 'upscale', false, 4)).toBe(
    'A WebP image holds at most 16383 pixels on a side, and photo.png would be 20000 × 4000 px. Choose a smaller size or another format.',
  );
  expect(targetSizeProblemFor(null, '', 'webp', items, 'denoise', true, 4)).toBe('');
  expect(targetSizeProblemFor(null, '', 'webp', items, 'video', false, 4)).toBe('');
  expect(targetSizeProblemFor(longEdge(1), 'draft error', 'webp', items, 'upscale', false, 4)).toBe(
    'draft error',
  );
});

describe('the too-large reason names the output format (GUI campaign A-08)', () => {
  it('a PNG result past 65535 px says LocalSR cannot write it, not that JPEG cannot hold it', () => {
    const warning = resultFormatWarning({ output_scale: 4, task: 'upscale' }, 'png', [20000, 200]);
    const tooLarge = translate('targetSize.error.tooLarge', {
      width: 20000,
      height: 200,
      outW: 80000,
      outH: 800,
    });
    expect(warning).toBe(tooLarge);
    expect(warning).not.toContain('JPEG');
    expect(resultFormatWarning({ output_scale: 4, task: 'upscale' }, 'tiff', [20000, 200])).toBe(
      tooLarge,
    );
    // JPEG and WebP keep their own fact.
    expect(resultFormatWarning({ output_scale: 4, task: 'upscale' }, 'jpg', [20000, 200])).toBe(
      '4× makes this photo 80000 px wide. A JPEG image holds at most 65500 pixels on a side.',
    );
  });

  it('a width target that makes the other side too large for PNG does not name JPEG', () => {
    expect(targetProblem({ kind: 'width', pixels: 10_000 }, 'png', [1000, 7000])).toBe(
      translate('targetSize.error.tooLarge', {
        width: 1000,
        height: 7000,
        outW: 10000,
        outH: 70000,
      }),
    );
  });

  it('shows the inline warning when a native scale exceeds the 1 GP pixel limit even within 65535 px per side (C3-07)', () => {
    const tooLarge = translate('targetSize.error.tooLarge', {
      width: 12000,
      height: 8400,
      outW: 48000,
      outH: 33600,
    });
    expect(resultFormatWarning({ output_scale: 4, task: 'upscale' }, 'png', [12000, 8400])).toBe(
      tooLarge,
    );
    expect(resultFormatWarning({ output_scale: 4, task: 'upscale' }, 'jpg', [12000, 8400])).toBe(
      tooLarge,
    );
    expect(resultFormatWarning({ output_scale: 2, task: 'upscale' }, 'png', [12000, 8400])).toBe(
      '',
    );
    expect(resultFormatWarning({ output_scale: 4, task: 'upscale' }, 'webp', [12000, 8400])).toBe(
      '4× makes this photo 48000 px wide. A WebP image holds at most 16383 pixels on a side.',
    );
  });
});
