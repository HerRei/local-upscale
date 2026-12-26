import { afterEach, describe, expect, it } from 'vitest';
import { suggestionView, type SuggestionContext } from './autopilot';
import { formatEta } from './eta-display';
import { formatDuration, formatRoughDuration, formatTimelineEnd, localTimeUnits } from './format';
import { resetLocaleForTests, setLocalePreference, type Translator } from './i18n';
import { runCell } from './modelTime';
import { queueSummary } from './queueRun';
import type { AutopilotPlan } from './types';
import { formatMediaTime } from './video-sync';

// Every shown duration carries the window language's unit marks (DEFERRED T15): lane 456 C7
// fixed only timeText; the model library rows, Benchmark, the queue summary, the ETA and the
// media durations still wrote "min", "s" and "h" in Chinese.

afterEach(() => resetLocaleForTests());

describe('time units in Chinese', () => {
  it('model library rows and Benchmark say 分钟, 秒 and 小时', () => {
    setLocalePreference('zh-CN');
    expect(formatRoughDuration(840)).toBe('≈ 14 分钟');
    expect(formatRoughDuration(30)).toBe('≈ 30 秒');
    expect(formatRoughDuration(4800)).toBe('≈ 1 小时 20 分钟');
    expect(formatRoughDuration(0.42, true)).toBe('≈ 0.4 秒');
    expect(formatRoughDuration(0.3)).toBe('不足 1 秒');
    expect(runCell({ model_id: 'm', unit: 'edit', seconds: 840, detail: { steps: 4 } })?.text).toBe(
      '≈ 14 分钟',
    );
  });

  it('elapsed times, video lengths and the queue summary say them too', () => {
    setLocalePreference('zh-CN');
    expect(formatDuration(45)).toBe('45 秒');
    expect(formatDuration(3 * 3600 + 7 * 60)).toBe('3 小时 7 分钟');
    expect(formatDuration(2 * 86400 + 5 * 3600)).toBe('2 天 5 小时');
    expect(formatDuration(125)).toBe('2:05');
    expect(queueSummary({ done: 11, failed: 1, cancelled: 0, skipped: 0, seconds: 180 })).toMatch(
      / · 3 分钟$/,
    );
    expect(queueSummary({ done: 2, failed: 0, cancelled: 0, skipped: 0, seconds: 4000 })).toMatch(
      / · 1 小时 7 分钟$/,
    );
  });

  it('the live ETA and the fractional timeline label say them too', () => {
    setLocalePreference('zh-CN');
    expect(formatEta(40)).toBe('40 秒');
    expect(formatEta(1800)).toBe('30 分钟');
    expect(formatEta(2 * 3600)).toBe('2 小时');
    expect(formatEta(26 * 3600)).toBe('1 天 2 小时');
    expect(formatTimelineEnd(1.5, true)).toBe('1.50 秒');
    expect(formatMediaTime(1.5, true)).toBe('1.50 秒');
  });

  it('English and German keep s, min, h and d', () => {
    for (const locale of ['en', 'de'] as const) {
      setLocalePreference(locale);
      expect(formatRoughDuration(840)).toBe('≈ 14 min');
      expect(formatDuration(3 * 3600 + 7 * 60)).toBe('3 h 7 min');
      expect(formatDuration(2 * 86400 + 5 * 3600)).toBe('2 d 5 h');
      expect(formatEta(40)).toBe('40 s');
      resetLocaleForTests();
    }
  });

  it('Japanese formats clock durations and localized time units cleanly', () => {
    setLocalePreference('ja');
    expect(formatDuration(125)).toBe('2:05');
    const jaTr: Translator = (key) => {
      const units: Record<string, string> = {
        'estimate.time.unitSecond': '秒',
        'estimate.time.unitMinute': '分',
        'estimate.time.unitHour': '時間',
        'estimate.time.unitDay': '日',
        'modelLibrary.duration.underOneSecondShort': '1 秒未満',
      };
      return units[key] ?? key;
    };
    expect(formatRoughDuration(840, false, jaTr)).toBe('≈ 14 分');
    expect(formatRoughDuration(30, false, jaTr)).toBe('≈ 30 秒');
    expect(formatRoughDuration(4800, false, jaTr)).toBe('≈ 1 時間 20 分');
    expect(formatRoughDuration(0.3, false, jaTr)).toBe('1 秒未満');
    expect(localTimeUnits('2 d 5 h', jaTr)).toBe('2 日 5 時間');
  });
});

describe('the time a suggestion adds', () => {
  const plan: AutopilotPlan = {
    plan_id: 'p1',
    media_id: 'a',
    quality: 'best',
    data_version: 'v',
    measured: true,
    check: 'checked',
    findings: [
      {
        defect: 'noise',
        level: 'strong',
        severity: 0.7,
        sure: true,
        evidence: { iso: 6400, crops_over: 8 },
      },
    ],
    regions: Array.from({ length: 9 }, () => ({ x: 0, y: 0, size: 224, noise: 0, jpeg: 0 })),
    state: 'suggest',
    change: { fix: 'noise', model_id: 'nafnet_sidd_width64', strength: 1 },
    reason: { code: 'found', args: { defect: 'noise', level: 'strong' } },
    notes: [],
    added_cost: 180,
    download_bytes: 0,
  };
  const context: SuggestionContext = {
    ticked: new Map(),
    modelName: (id) => id,
    photoName: (id) => id,
    addedSeconds: 180,
    qualityName: 'Best',
    formatBytes: (bytes) => `${Math.round(bytes / 1e6)} MB`,
    formatTime: (seconds) => formatRoughDuration(seconds),
  };

  it('says "about" in the window language, not in English', () => {
    const cost = () => (suggestionView(plan, context)?.suggested as { cost: string }).cost;
    setLocalePreference('de');
    expect(cost()).toBe('zusätzlich etwa 3 min');
    setLocalePreference('zh-CN');
    expect(cost()).toBe('增加 约 3 分钟');
  });
});
