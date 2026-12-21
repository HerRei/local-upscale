import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { benchmarkRuntimeDetail, benchmarkStageDetail } from './benchmarkStatus';
import { resetLocaleForTests, setLocalePreference } from './i18n';

describe('benchmark status detail from the host', () => {
  beforeEach(() => setLocalePreference('de'));
  afterEach(resetLocaleForTests);

  it.each([
    ['Benchmark · 24 stages · warming up.', 'Benchmark · 24 Phasen · Aufwärmen.'],
    ['Phase quick:cpu-s2 · 2 of 24.', 'Phase Schnell · 2 von 24'],
    ['best · cpu · s2 · started.', 'Beste · gestartet'],
    ['best · cuda · 0 · s2 · iteration 1 of 3.', 'Beste · Durchlauf 1 von 3'],
    ['cleanup · cpu · s3 · progress.', 'Bereinigung · Messung läuft'],
    ['models · cpu · span_photo_x4 · completed.', 'Modellgeschwindigkeiten · abgeschlossen'],
    ['mps · s1-classroom · iteration 8.', 'Messung · Durchlauf 8'],
    ['Measured 2 of 24 frames.', '2 von 24 Frames gemessen'],
    ['Recommended: CPU (37.5 s / input MP).', 'Empfohlen: CPU (37,5 s / Eingabe-MP)'],
  ])('translates %s', (status_detail, expected) => {
    expect(benchmarkRuntimeDetail({ status_title: 'Benchmark running', status_detail })).toBe(
      expected,
    );
  });

  it('formats iteration counts using the selected language', () => {
    expect(benchmarkStageDetail('models:cpu:span_photo_x4', 'progress', 1000, 2000)).toBe(
      'Modellgeschwindigkeiten · Durchlauf 1.000 von 2.000',
    );
  });

  it('leaves unrelated host detail alone', () => {
    const status_detail = 'Some other task · started.';
    expect(benchmarkRuntimeDetail({ status_title: 'Processing', status_detail })).toBe(
      status_detail,
    );
  });
});
