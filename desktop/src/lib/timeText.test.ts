import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { resetLocaleForTests, setLocalePreference } from './i18n';
import { isOldMeasurement, timeText } from './timeText';
import type { Estimate } from './types';

const estimate = (fields: Partial<Estimate> = {}): Estimate => ({
  seconds: 240,
  low: 120,
  high: 480,
  source: 'catalog',
  measured_at: null,
  parts: [],
  device_name: 'Apple GPU',
  class_name: 'Apple M1 Pro class',
  ...fields,
});

describe('timeText', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-13T12:00:00'));
  });
  afterEach(() => vi.useRealTimers());

  it('uses a range and source words for a rough estimate', () => {
    const text = timeText(estimate(), { form: 'line' });
    expect(text.text).toBe('about 2 to 8 min');
    expect(text.label).toBe('rough estimate');
    expect(text.title).toContain('A rough estimate for Apple M1 Pro class.');
    expect(text.spoken).toBe('about 2 to 8 minutes, rough estimate');
  });
  it.each([
    ['en', 'up to 3 s', 'up to 3 seconds', 'rough estimate', 'about under'],
    ['de', 'bis 3 s', 'bis 3 Sekunden', 'grobe Schätzung', 'etwa unter'],
  ] as const)(
    'uses an upper bound for a subsecond range in %s',
    (locale, short, spoken, label, bad) => {
      setLocalePreference(locale);
      try {
        for (const form of ['line', 'cell'] as const) {
          const text = timeText(estimate({ seconds: 1.5, low: 0.4, high: 3 }), { form });
          expect(text.text).toBe(short);
          expect(text.bareText).toBe(short);
          expect(text.label).toBe(label);
          expect(text.spoken).toBe(`${spoken}, ${label}`);
          expect(text.plainSpoken).toBe(spoken);
          expect(text.text).not.toContain(bad);
          expect(text.spoken).not.toContain(bad);
        }
      } finally {
        resetLocaleForTests();
      }
    },
  );
  it('uses the old host number as a job estimate', () => {
    expect(timeText(240, { form: 'cell' })).toMatchObject({ text: '≈ 4 min', label: '' });
  });
  it('labels a measurement without its date, and an old one as old measurement', () => {
    const today = new Date('2026-12-13T10:00:00').getTime() / 1000;
    const measured = timeText(estimate({ source: 'probe', measured_at: today }), { form: 'line' });
    expect(measured.label).toBe('measured');
    expect(measured.title).toBe('Measured on Apple GPU today.');
    const old = new Date('2025-08-03T10:00:00').getTime() / 1000;
    const stale = timeText(
      estimate({
        source: 'probe',
        measured_at: old,
        parts: [
          {
            model_id: 'x',
            stage: 'x',
            seconds: 240,
            source: 'probe',
            measured_at: old,
            stale: 'age',
          },
        ],
      }),
      { form: 'line' },
    );
    expect(stale.label).toBe('old measurement');
    expect(stale.spoken).toBe('about 4 minutes, old measurement');
  });
  it('a stale estimate is labelled old measurement and keeps the date in its title', () => {
    const at = new Date('2026-12-05T10:00:00').getTime() / 1000;
    const text = timeText(
      estimate({
        source: 'probe',
        measured_at: at,
        parts: [
          {
            model_id: 'x',
            stage: 'x',
            seconds: 240,
            source: 'probe',
            measured_at: at,
            stale: 'version',
          },
        ],
      }),
      { form: 'line' },
    );
    expect(text.label).toBe('old measurement');
    expect(text.label).not.toContain('5 Dec');
    expect(text.title).toBe(
      'Measured on 5 Dec, before an update. Improve estimate measures it again.',
    );
  });
  it('collapses equal range ends and keeps differing units', () => {
    expect(timeText(estimate({ low: 120, high: 120 }), { form: 'line' }).text).toBe('about 2 min');
    expect(timeText(estimate({ low: 40, high: 180 }), { form: 'line' }).text).toBe(
      'about 40 s to 3 min',
    );
    expect(timeText(estimate({ low: 3000, high: 13800 }), { form: 'line' }).text).toBe(
      'about 50 min to 3 h 50 min',
    );
  });
  it('keeps your jobs unlabelled with two samples', () => {
    expect(timeText(estimate({ source: 'job', whole_job: true }), { form: 'line' }).label).toBe('');
  });
  it('distinguishes a single job, an anchor, shared results and a version-stale measurement', () => {
    const at = new Date('2026-12-12T10:00:00').getTime() / 1000;
    const part = {
      model_id: 'Photo M',
      stage: 'upscale',
      seconds: 240,
      source: 'job' as const,
      measured_at: at,
      samples: 1,
    };
    expect(timeText(estimate({ source: 'job', measured_at: at, parts: [part] })).title).toBe(
      'Measured in one of your jobs on Apple GPU on 12 Dec.',
    );
    expect(
      timeText(
        estimate({
          source: 'anchor',
          measured_at: at,
          parts: [{ ...part, source: 'anchor', anchor_model_id: 'Photo S' }],
        }),
      ).title,
    ).toBe('Estimated from how fast Photo S ran here on 12 Dec.');
    expect(timeText(estimate({ source: 'shared', shared_count: 8 })).title).toBe(
      'Estimated from 8 shared results for Apple M1 Pro class.',
    );
    expect(
      timeText(
        estimate({
          source: 'probe',
          measured_at: at,
          parts: [{ ...part, source: 'probe', stale: 'version' }],
        }),
      ).title,
    ).toBe('Measured on 12 Dec, before an update. Improve estimate measures it again.');
    // The date is only in the title: the label and the spoken text say measured.
    const measured = timeText(estimate({ source: 'probe', measured_at: at }));
    expect(measured.label).toBe('measured');
    expect(measured.spoken).toBe('about 4 minutes, measured');
    expect(measured.title).toBe('Measured on Apple GPU on 12 Dec.');
  });
  it('labels a time from the benchmark model-type tests as an estimate', () => {
    const at = new Date('2026-12-12T10:00:00').getTime() / 1000;
    const text = timeText(estimate({ source: 'arch', measured_at: at }), { form: 'cell' });
    expect(text.label).toBe('estimate');
    expect(text.title).toBe('Estimated from speed tests of similar models on this computer.');
  });
  it('describes mixed sources and does not require optional fields', () => {
    const part = {
      model_id: 'Photo M',
      stage: 'upscale',
      seconds: 10,
      source: 'probe' as const,
      measured_at: null,
    };
    const text = timeText(
      estimate({
        source: 'anchor',
        parts: [part, { ...part, model_id: 'Noise', source: 'anchor' }],
      }),
    );
    expect(text.title).toContain('Photo M measured; Noise estimate.');
    expect(
      timeText(
        estimate({
          source: 'anchor',
          parts: [part, { ...part, model_id: 'Noise', source: 'anchor' }],
        }),
        { form: 'line', modelName: (id) => `Named ${id}` },
      ).title,
    ).toContain('Named Photo M measured; Named Noise estimate.');
    expect(timeText({ seconds: 10, source: 'catalog' } as Estimate).text).toBe('about 10 s');
    expect(timeText(null).text).toBe('No time yet');
  });
  it('formats per-frame fractions and rounds a range outward', () => {
    expect(timeText(estimate({ seconds: 0.4, source: 'probe' })).text).toBe('under 1 s');
    expect(
      timeText(estimate({ seconds: 0.4, source: 'probe' }), { form: 'cell', frames: true }).text,
    ).toBe('≈ 0.4 s');
    expect(timeText(estimate({ seconds: 1.5, low: 1, high: 3 })).text).toBe('about 1 to 3 s');
    expect(
      timeText(estimate({ seconds: 1.5, low: 0.4, high: 3 }), { form: 'cell', frames: true }).text,
    ).toBe('≈ 0.4 to 3 s');
    expect(timeText(estimate({ low: 121, high: 440 }), { form: 'line' }).text).toBe(
      'about 2 to 8 min',
    );
  });
});

describe('isOldMeasurement', () => {
  const at = 1797040000;
  const job = (stale?: 'age' | 'version', measuredAt: number | null = at): Estimate => ({
    seconds: 5,
    low: 5,
    high: 5,
    source: 'job',
    measured_at: measuredAt,
    parts: [
      { model_id: 'one', stage: 'upscale', seconds: 5, source: 'job', measured_at: at, stale },
    ],
  });

  it('is true exactly when timeText labels the time an old measurement', () => {
    for (const estimate of [job('age'), job('version'), job(), job('age', null)]) {
      const old = isOldMeasurement(estimate);
      const plain = timeText(estimate, { form: 'cell' }).label;
      const fresh = timeText({ ...estimate, parts: [] }, { form: 'cell' }).label;
      expect(old).toBe(Boolean(estimate.parts?.[0]?.stale && estimate.measured_at));
      if (old) expect(plain).not.toBe(fresh);
    }
  });
});
