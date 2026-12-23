import { describe, expect, it } from 'vitest';
import { explainPlan, moreDetailText, quickerText } from './explainPlan';
import { translate, type Translator } from './i18n';
import type { AutopilotAlternative, AutopilotPlan, Estimate } from './types';

const estimate = (seconds: number, source: Estimate['source'] = 'probe'): Estimate => ({
  seconds,
  low: seconds,
  high: seconds,
  source,
  measured_at: null,
  parts: [],
});
const modelName = (id: string) => ({ a: 'Photo M', b: 'Photo S', c: 'HAT-L' })[id] ?? 'a model';
const plan = (explain: NonNullable<AutopilotPlan['explain']>) =>
  ({ quality: 'best', change: { content: 'photo', output_scale: 2 }, explain }) as AutopilotPlan;

describe('explanation and quicker wording', () => {
  it('uses measured times, memory, crop counts, and small samples without scores', () => {
    const rows = explainPlan(
      plan([
        {
          element: 'upscaler',
          action: 'set',
          chosen: 'a',
          because: [
            { code: 'quality_rank', args: {} },
            { code: 'fits', args: {} },
          ],
          rejected: [
            {
              id: 'b',
              reason: { code: 'slower', args: { factor: 3, seconds: 180, chosen_seconds: 60 } },
            },
            {
              id: 'c',
              reason: {
                code: 'too_heavy',
                args: { needs_mb: 6144, has_mb: 4096, shared_memory: false },
              },
            },
            { id: 'x', reason: { code: 'licence', args: {} } },
          ],
        },
        {
          element: 'fix:noise',
          action: 'set',
          chosen: 'a',
          because: [
            { code: 'found', args: { level: 'clear', defect: 'noise', places: 7, of: 9 } },
            { code: 'strength', args: { strength: 0.5 } },
            { code: 'helped', args: { chance: 0.84, count: 9, helped_count: 8 } },
          ],
          rejected: [],
          estimate: estimate(40),
        },
        {
          element: 'step:faces',
          action: 'skip',
          because: [{ code: 'faces_sharp', args: { count: 1 } }],
          rejected: [],
        },
      ]),
      modelName,
    );
    expect(rows[0].text).toBe('Photo M: the best model for Photo at Best that runs well here.');
    expect(rows[0].rejected).toEqual([
      'Not Photo S: about 3 min instead of 1 min.',
      'Not HAT-L: needs 6 GB, this graphics card has 4 GB.',
    ]);
    expect(rows[1].text).toContain('clear noise in 7 of 9 places.');
    expect(rows[1].text).toContain('It helped in 8 of 9 test photos like this.');
    expect(rows[1].text).toContain('Adds about 40 s.');
    expect(rows[2].text).toBe('Left off: the one face is large and sharp.');
  });
  it('omits unknown codes and limits rejected options to two per element and six in all', () => {
    const rows = explainPlan(
      plan(
        Array.from({ length: 4 }, (_, i) => ({
          element: `fix:${i}`,
          action: 'set',
          because: [{ code: 'future', args: {} }],
          rejected: Array.from({ length: 3 }, () => ({
            id: 'a',
            reason: { code: 'licence', args: {} },
          })),
        })),
      ),
      modelName,
    );
    expect(rows.map((row) => row.rejected.length)).toEqual([2, 2, 2]);
    expect(
      explainPlan(
        plan([
          {
            element: 'content',
            action: 'keep',
            because: [{ code: 'kept_setting', args: {} }],
            rejected: [],
          },
        ]),
        modelName,
      ),
    ).toEqual([]);
  });
  it('uses the selected size instead of inventing a scale when the change omits it', () => {
    const input = plan([
      {
        element: 'size',
        action: 'keep',
        chosen: '4',
        because: [{ code: 'upscale_reason', args: { reason: 'small', width: 800, height: 600 } }],
        rejected: [],
      },
    ]);
    input.change = undefined;
    expect(explainPlan(input, modelName)[0].text).toBe('4×: the photo is small, 800 × 600.');
  });
  it('shows a ratio when either estimate is rough', () => {
    const alt: AutopilotAlternative = {
      kind: 'quicker',
      plan_id: 'q',
      change: { fix: 'noise', model_id: 'a', strength: 1 },
      saved_seconds: 420,
      download_bytes: 0,
      estimate: estimate(120, 'catalog'),
      main_estimate: estimate(540),
      notes: [
        { code: 'upscaler_switch', args: { model_id: 'b', previous_model_id: 'a' } },
        { code: 'removed_fix', args: { fix: 'noise' } },
      ],
    };
    expect(quickerText(alt, modelName)).toEqual({
      time: 'about 5 times as fast · rough estimate',
      detail: 'Photo S instead of Photo M · no Noise fix',
    });
  });

  it('formats More detail time, Fable warning, and Use title from model name', () => {
    const alt: AutopilotAlternative = {
      kind: 'more_detail',
      plan_id: 'md',
      change: { fix: '', model_id: '', strength: 1, upscaler_model_id: 'kandinsky_imagesr_2_q8' },
      saved_seconds: -300,
      download_bytes: 4_400_000_000,
      estimate: estimate(840, 'anchor'),
      main_estimate: estimate(540),
      generative: { model_id: 'kandinsky_imagesr_2_q8', creativity: 'faithful' },
      notes: [],
    };
    expect(
      moreDetailText(
        alt,
        (id) => (id === 'kandinsky_imagesr_2_q8' ? 'Kandinsky ImageSR 2.0 Q8' : 'a model'),
        'Apple GPU',
      ),
    ).toEqual({
      time: 'about 14 min · estimate',
      title: 'Estimated from how fast another model ran here.',
      warning: 'Kandinsky ImageSR 2.0 Q8 redraws fine detail. It is not recovered from the photo.',
      useTitle:
        "Uses Kandinsky ImageSR 2.0 Q8 for the upscale. Fine texture will be new, not the photo's own. Undo brings your settings back.",
    });
    expect(moreDetailText(alt, () => 'a model').warning).toBe(
      'Kandinsky ImageSR redraws fine detail. It is not recovered from the photo.',
    );
  });
});

describe('the best-model sentence', () => {
  const upscaler = {
    element: 'upscaler',
    action: 'set',
    chosen: 'a',
    because: [
      { code: 'quality_rank', args: {} },
      { code: 'fits', args: {} },
    ],
    rejected: [],
  } as NonNullable<AutopilotPlan['explain']>[number];
  const german: Translator = (key, params) => translate(key, params, 'de');

  it('names the content as a word of its own, not glued to "model"', () => {
    const text = explainPlan(plan([upscaler]), modelName, german)[0].text;
    expect(text).toBe('Photo M: das beste Modell für Foto bei Best, das hier gut läuft.');
  });

  it('leaves the content out when the plan has none', () => {
    const none = { quality: 'best', explain: [upscaler] } as AutopilotPlan;
    expect(explainPlan(none, modelName)[0].text).toBe(
      'Photo M: the best model at Best that runs well here.',
    );
  });

  it('translates the content word in every explanation sentence (V7)', () => {
    // A translator that renders the content words in "German" and leaves the rest as keys.
    const words: Record<string, string> = {
      'recipes.media.photo': 'Foto',
      'modelLibrary.group.illustration': 'Illustration',
    };
    const de: Translator = (key, params) =>
      words[key] ?? `${key}${params ? JSON.stringify(params) : ''}`;
    const rows = explainPlan(
      plan([
        {
          element: 'content',
          action: 'set',
          chosen: 'illustration',
          because: [{ code: 'kept_setting', args: {} }],
          rejected: [],
        },
        {
          element: 'upscaler',
          action: 'set',
          chosen: 'a',
          because: [{ code: 'content_fit', args: { content: 'illustration' } }],
          rejected: [
            {
              id: 'b',
              reason: { code: 'not_for_content', args: { content: ['illustration', 'photo'] } },
            },
            { id: 'c', reason: { code: 'lower_quality', args: {} } },
          ],
        },
      ]),
      modelName,
      de,
    );
    expect(rows[0].text).toContain('"content":"Illustration"');
    expect(rows[1].text).toContain('"content":"Illustration"');
    expect(rows[1].rejected.join(' ')).toContain('"content":"Illustration, Foto"');
    expect(rows[1].rejected.join(' ')).not.toContain('illustration');
  });
});
