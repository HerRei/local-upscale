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
    expect(text.label).toBe('estimate');
    expect(text.title).toContain('A rough estimate for Apple M1 Pro class.');
    expect(text.spoken).toBe('about 2 to 8 minutes, estimate');
  });
  it.each([
    ['en', 'cpu', 'A rough estimate for CPU class.'],
    ['de', 'cpu', 'Grobe Schätzung für die CPU-Klasse.'],
    ['zh-CN', 'cpu', '适用于CPU 级别的粗略预估。'],
    ['de', 'apple_m1_pro', 'Grobe Schätzung für die Klasse Apple M1 Pro.'],
    ['de', 'Apple M1 Pro class', 'Grobe Schätzung für die Klasse Apple M1 Pro.'],
    ['de', 'discrete_gpu', 'Grobe Schätzung für die Klasse dedizierte GPU.'],
  ] as const)('names the hardware class in %s for %s (D2-07)', (locale, className, title) => {
    setLocalePreference(locale);
    try {
      expect(timeText(estimate({ class_name: className }), { form: 'line' }).title).toContain(
        title,
      );
    } finally {
      resetLocaleForTests();
    }
  });
  it.each([
    ['en', 'up to 3 s', 'up to 3 seconds', 'estimate', 'about under'],
    ['de', 'bis 3 s', 'bis 3 Sekunden', 'Schätzung', 'etwa unter'],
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
  it('writes Chinese estimates with 秒, 分钟 and 小时, ranges and counts included (C7)', () => {
    setLocalePreference('zh-CN');
    try {
      const range = timeText(estimate(), { form: 'line' });
      expect(range.text).toBe('约 2 至 8 分钟');
      const counted = timeText(estimate({ seconds: 1680, low: 1500, high: 1800 }), {
        form: 'foot',
        count: 12,
        kind: 'edits',
      });
      expect(counted.text).toBe('25 至 30 分钟（12 edits）');
      expect(timeText(estimate({ low: 40, high: 180 }), { form: 'foot' }).text).toBe(
        '40 秒 至 3 分钟',
      );
      expect(
        timeText(estimate({ seconds: 4800, low: 4800, high: 4800 }), { form: 'cell' }).text,
      ).toBe('≈ 1 小时 20 分钟');
      // The spoken text keeps its own words.
      expect(range.spoken).toContain('分钟');
      expect(range.spoken).not.toContain('min');
    } finally {
      resetLocaleForTests();
    }
  });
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
      'Measured on 5 Dec, before an update. The benchmark measures it again.',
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
    ).toBe('Measured on 12 Dec, before an update. The benchmark measures it again.');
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

describe('timeText foot form', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-13T12:00:00'));
  });
  afterEach(() => {
    resetLocaleForTests();
    vi.useRealTimers();
  });

  const foot = (
    value: Estimate | number | null | undefined,
    extra: Partial<Parameters<typeof timeText>[1]> = {},
  ) => timeText(value, { form: 'foot', ...extra });

  it('drops "about" and "rough" for rough/shared/stale estimates and marks them as benchmark links', () => {
    const rough = foot(
      estimate({
        seconds: 110,
        low: 40,
        high: 180,
        improve: { models: 1, of: 1, seconds: 15 },
      }),
    );
    expect(rough.text).toBe('40 s to 3 min');
    expect(rough.label).toBe('estimate');
    expect(rough.action).toBe('benchmark');
    expect(rough.title).toBe(
      'A rough estimate for Apple M1 Pro class. Opens the benchmark, which measures this computer.',
    );
    expect(rough.spoken).toBe('about 40 seconds to 3 minutes, estimate');

    const shared = foot(estimate({ source: 'shared', seconds: 4800, shared_count: 8 }));
    expect(shared.text).toBe('1 h 20 min');
    expect(shared.label).toBe('estimate');
    expect(shared.action).toBe('benchmark');
    expect(shared.title).toBe(
      'Estimated from 8 shared results for Apple M1 Pro class. Opens the benchmark, which measures this computer.',
    );
    expect(shared.spoken).toBe('about 1 hour 20 minutes, estimate');

    const at = new Date('2026-12-05T10:00:00').getTime() / 1000;
    const staleAge = foot(
      estimate({
        source: 'probe',
        seconds: 240,
        measured_at: at,
        parts: [
          {
            model_id: 'x',
            stage: 'x',
            seconds: 240,
            source: 'probe',
            measured_at: at,
            stale: 'age',
          },
        ],
      }),
    );
    expect(staleAge.text).toBe('4 min');
    expect(staleAge.label).toBe('estimate');
    expect(staleAge.action).toBe('benchmark');
    expect(staleAge.title).toBe(
      'Last measured on 5 Dec. The benchmark measures it again. Opens the benchmark, which measures this computer.',
    );
    expect(staleAge.spoken).toBe('about 4 minutes, estimate');

    const staleVersion = foot(
      estimate({
        source: 'probe',
        seconds: 240,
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
    );
    expect(staleVersion.label).toBe('estimate');
    expect(staleVersion.action).toBe('benchmark');
    expect(staleVersion.title).toBe(
      'Measured on 5 Dec, before an update. The benchmark measures it again. Opens the benchmark, which measures this computer.',
    );
  });

  it('labels measured and job times as plain measured without "about"', () => {
    const at = new Date('2026-12-12T10:00:00').getTime() / 1000;
    const cases: Array<[string, Estimate | number, string]> = [
      [
        'probe',
        estimate({ source: 'probe', seconds: 240, measured_at: at }),
        'Measured on Apple GPU on 12 Dec.',
      ],
      [
        'benchmark',
        estimate({ source: 'benchmark', seconds: 240, measured_at: at }),
        'Measured on Apple GPU on 12 Dec.',
      ],
      [
        'job single',
        estimate({
          source: 'job',
          seconds: 240,
          measured_at: at,
          parts: [
            {
              model_id: 'm',
              stage: 'upscale',
              seconds: 240,
              source: 'job',
              measured_at: at,
              samples: 1,
            },
          ],
        }),
        'Measured in one of your jobs on Apple GPU on 12 Dec.',
      ],
      [
        'job multi',
        estimate({ source: 'job', seconds: 240, whole_job: true, measured_at: at }),
        'From your own jobs on Apple GPU, last on 12 Dec.',
      ],
      ['scalar job', 240, 'From your own jobs on this device.'],
      [
        'anchor',
        estimate({
          source: 'anchor',
          seconds: 240,
          measured_at: at,
          parts: [
            {
              model_id: 'm',
              stage: 'upscale',
              seconds: 240,
              source: 'anchor',
              measured_at: at,
              anchor_model_id: 'Photo S',
            },
          ],
        }),
        'Estimated from how fast Photo S ran here on 12 Dec.',
      ],
      [
        'arch',
        estimate({ source: 'arch', seconds: 240, measured_at: at }),
        'Estimated from speed tests of similar models on this computer.',
      ],
    ];
    for (const [name, value, expectedTitle] of cases) {
      const result = foot(value);
      // R1-04 / A2-06: a time scaled from another model or similar models was not measured.
      const word = name === 'anchor' || name === 'arch' ? 'estimate' : 'measured';
      expect(result.text).toBe('4 min');
      expect(result.label).toBe(word);
      expect(result.action).toBeUndefined();
      expect(result.title).toBe(expectedTitle);
      expect(result.spoken).toBe(`about 4 minutes, ${word}`);
    }
  });

  it('says "today" without "on" for a time measured today (A2-10)', () => {
    const today = new Date('2026-12-13T10:00:00').getTime() / 1000;
    const anchorPart = {
      model_id: 'm',
      stage: 'upscale',
      seconds: 240,
      source: 'anchor' as const,
      measured_at: today,
      anchor_model_id: 'Photo M',
    };
    expect(
      foot(estimate({ source: 'anchor', measured_at: today, parts: [anchorPart] })).title,
    ).toBe('Estimated from how fast Photo M ran here today.');
    expect(
      foot(estimate({ source: 'job', whole_job: true, measured_at: today, seconds: 7 })).title,
    ).toBe('From your own jobs on Apple GPU, last run today.');
    expect(
      foot(
        estimate({
          source: 'job',
          seconds: 7,
          measured_at: today,
          parts: [{ ...anchorPart, source: 'job', anchor_model_id: undefined, stale: 'version' }],
        }),
      ).title,
    ).toBe(
      'Measured today, before an update. The benchmark measures it again. Opens the benchmark, which measures this computer.',
    );
  });

  it('offers Measure it when no time exists and plain measuring… while the benchmark runs', () => {
    const empty = foot(null, { deviceName: 'Apple GPU' });
    expect(empty.text).toBe('No time yet');
    expect(empty.label).toBe('Measure it');
    expect(empty.action).toBe('benchmark');
    expect(empty.title).toBe(
      'LocalSR has not timed this on Apple GPU yet. Opens the benchmark, which measures this computer.',
    );

    const running = foot(estimate({ low: 40, high: 180 }), { benchmarkRunning: true });
    expect(running.text).toBe('40 s to 3 min');
    expect(running.label).toBe('measuring…');
    expect(running.action).toBeUndefined();

    setLocalePreference('de');
    const deRough = foot(estimate({ low: 40, high: 180 }));
    expect(deRough.text).toBe('40 s bis 3 min');
    expect(deRough.label).toBe('Schätzung');
    expect(deRough.action).toBe('benchmark');
    expect(deRough.title).toContain('Öffnet den Benchmark, der diesen Computer misst.');

    const deEmpty = foot(null, { deviceName: 'Apple GPU' });
    expect(deEmpty.label).toBe('Messen');
    expect(deEmpty.action).toBe('benchmark');

    const deRunning = foot(estimate({ low: 40, high: 180 }), { benchmarkRunning: true });
    expect(deRunning.label).toBe('Messung läuft …');
    expect(deRunning.action).toBeUndefined();
  });
});
