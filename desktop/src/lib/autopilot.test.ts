import { describe, expect, it } from 'vitest';
import {
  confident,
  evidenceSentences,
  findingWords,
  suggestionView,
  type SuggestionContext,
} from './autopilot';
import type { AutopilotFinding, AutopilotPlan } from './types';

const noise = (level: AutopilotFinding['level'], sure = true): AutopilotFinding => ({
  defect: 'noise',
  level,
  severity: 0.7,
  sure,
  evidence: { iso: 6400, crops_over: 8 },
});
const jpeg = (level: AutopilotFinding['level'], sure = true): AutopilotFinding => ({
  defect: 'jpeg',
  level,
  severity: 0.6,
  sure,
  evidence: { table_quality: 92, grid_crops: 7 },
});

function plan(fields: Partial<AutopilotPlan> = {}): AutopilotPlan {
  return {
    plan_id: 'p1',
    media_id: 'a',
    quality: 'best',
    data_version: 'v',
    measured: true,
    check: 'checked',
    findings: [noise('strong'), jpeg('none')],
    regions: Array.from({ length: 9 }, () => ({ x: 0, y: 0, size: 224, noise: 0, jpeg: 0 })),
    state: 'suggest',
    change: { fix: 'noise', model_id: 'nafnet_sidd_width64', strength: 1 },
    reason: { code: 'found', args: { defect: 'noise', level: 'strong' } },
    notes: [],
    added_cost: 79,
    download_bytes: 0,
    ...fields,
  };
}

const context = (fields: Partial<SuggestionContext> = {}): SuggestionContext => ({
  ticked: new Map(),
  modelName: (id) => (id === 'nafnet_sidd_width64' ? 'NAFNet SIDD Width64' : id),
  photoName: (id) => (id === 'other' ? 'IMG_0412.jpg' : id),
  addedSeconds: 180,
  qualityName: 'Best',
  formatBytes: (bytes) => `${Math.round(bytes / 1e6)} MB`,
  formatTime: (seconds) => `≈ ${Math.round(seconds / 60)} min`,
  ...fields,
});

describe('the words of a finding', () => {
  it('names levels, and never gives JPEG damage a quality number', () => {
    expect(findingWords(noise('strong'))).toBe('Strong noise');
    expect(findingWords(noise('clear'))).toBe('Clear noise');
    expect(findingWords(jpeg('strong'))).toBe('Heavy JPEG compression');
    expect(findingWords(jpeg('clear'))).toBe('Clear JPEG compression');
    expect(findingWords(jpeg('clear'))).not.toMatch(/\d/);
    expect(findingWords(noise('none'))).toBe('');
  });

  it('only a sure Clear or Strong finding leads anywhere', () => {
    const found = confident([
      noise('slight'),
      noise('clear', false),
      jpeg('strong'),
      noise('none'),
    ]);
    expect(found.map((finding) => finding.defect)).toEqual(['jpeg']);
  });

  it('the ? gives each piece of evidence one sentence', () => {
    expect(evidenceSentences([noise('strong'), jpeg('strong')], 9)).toEqual([
      'ISO 6400 in the file',
      'Noise in 8 of 9 places checked',
      'Blocks along the 8-pixel grid in 7 of 9 places checked',
    ]);
    expect(evidenceSentences([noise('slight')], 9)).toEqual([]);
  });
});

describe('Found and Suggested (4.1)', () => {
  it('shows nothing while Suggestions are off, and for no photo', () => {
    expect(suggestionView(undefined, context())).toBeNull();
    expect(
      suggestionView(
        plan({ check: 'not_offered', state: 'none', reason: { code: 'no_photo', args: {} } }),
        context(),
      ),
    ).toBeNull();
  });

  it('not checked yet: the button, and no Suggested', () => {
    const view = suggestionView(plan({ check: 'not_checked', state: 'none' }), context())!;
    expect(view.found.action).toEqual({ kind: 'check', label: 'Check this photo' });
    expect(view.found.text).toBe('');
    expect(view.suggested).toBeUndefined();
  });

  it('checking, and failed with Try again', () => {
    expect(suggestionView(plan({ check: 'checking', state: 'none' }), context())!.found.text).toBe(
      'Checking this photo…',
    );
    const failed = suggestionView(plan({ check: 'failed', state: 'none' }), context())!;
    expect(failed.found.text).toBe('Could not check this photo.');
    expect(failed.found.action).toEqual({ kind: 'retry', label: 'Try again' });
  });

  it('the helper model is missing: the button names its download', () => {
    const view = suggestionView(
      plan({ check: 'model_missing', state: 'none', download_bytes: 9_000_000 }),
      context(),
    )!;
    expect(view.found.action).toEqual({
      kind: 'download',
      label: 'Check this photo · 9 MB download',
    });
  });

  it('cannot check: says why, from the engine, without a second full stop', () => {
    const view = suggestionView(
      plan({
        check: 'unsupported',
        state: 'none',
        reason: { code: 'cannot_check', args: { message: 'HDR pictures are not checked yet.' } },
      }),
      context(),
    )!;
    expect(view.found.text).toBe('Not checked: HDR pictures are not checked yet');
    expect(view.suggested).toBeUndefined();
  });

  it('settings the check does not cover read Not offered, and 3× names its scale', () => {
    const offered = (code: string, args = {}) =>
      suggestionView(
        plan({ check: 'not_offered', state: 'none', reason: { code, args } }),
        context(),
      )!;
    expect(offered('size', { scale: 3 }).found.text).toBe('Not offered: Not measured at 3×');
    expect(offered('several_photos', { count: 2 }).found.text).toMatch(/^Not offered: /);
    expect(offered('video').found.text).toMatch(/^Not offered: /);
    expect(offered('not_photo', { content: 'illustration' }).suggested).toBeUndefined();
  });

  it('checked, nothing clear: No confident finding, and no Suggested', () => {
    const view = suggestionView(
      plan({
        findings: [noise('slight'), jpeg('none')],
        state: 'none',
        change: undefined,
        reason: { code: 'no_confident_finding', args: {} },
      }),
      context(),
    )!;
    expect(view.found.text).toBe('No confident finding');
    expect(view.suggested).toBeUndefined();
  });

  it('a finding and a plan worth it: the exact change, its cost, Use', () => {
    const view = suggestionView(plan({ download_bytes: 464_000_000 }), context())!;
    expect(view.found.text).toBe('Strong noise');
    // The ? says what the plan does, after the evidence.
    expect(view.found.tip).toMatch(
      /ISO 6400 in the file.*Ticking Noise runs NAFNet SIDD Width64 at Full strength$/,
    );
    expect(view.suggested).toMatchObject({
      change: 'Tick Noise · NAFNet SIDD Width64 · Full',
      cost: 'adds about 3 min · 464 MB download',
      use: true,
      undo: false,
    });
  });

  it('leaves out a time it cannot know and a download it does not need', () => {
    const view = suggestionView(plan(), context({ addedSeconds: undefined }))!;
    expect((view.suggested as { cost: string }).cost).toBe('');
  });

  it('a row that is ticked is changed, not ticked again; a strength shows its name', () => {
    const view = suggestionView(
      plan({ change: { fix: 'noise', model_id: 'nafnet_sidd_width64', strength: 0.7 } }),
      context({ ticked: new Map([['noise', { model_id: 'other', strength: 1 }]]) }),
    )!;
    expect((view.suggested as { change: string }).change).toBe(
      'Change Noise · NAFNet SIDD Width64 · Medium',
    );
  });

  it('a finding and no plan worth it: says so at this Quality, and what Best would do', () => {
    const none = plan({
      state: 'nothing_at_quality',
      change: undefined,
      reason: { code: 'no_extra_fix', args: { why: 'time', best_would: 'noise' } },
    });
    expect(suggestionView(none, context({ qualityName: 'Quick' }))!.suggested).toMatchObject({
      text: 'No extra fix at Quick, Best would tick Noise',
    });
    const without = plan({
      state: 'nothing_at_quality',
      change: undefined,
      reason: { code: 'no_extra_fix', args: { why: 'time' } },
    });
    expect(suggestionView(without, context({ qualityName: 'Quick' }))!.suggested).toMatchObject({
      text: 'No extra fix at Quick',
    });
  });

  it('the settings already do it: Already matches, which is not In use', () => {
    const view = suggestionView(plan({ state: 'matches' }), context())!;
    expect(view.suggested).toMatchObject({ text: 'Already matches', undo: false });
  });

  it('applied on this photo: In use for this photo, with Undo', () => {
    const view = suggestionView(
      plan({
        state: 'matches',
        applied: { media_id: 'a', plan_id: 'p0', fields: { fix: 'noise', tick: true } },
      }),
      context(),
    )!;
    expect(view.suggested).toMatchObject({ text: 'In use for this photo', undo: true });
  });

  it('applied for another photo and still ticked: one line above, naming that photo', () => {
    const applied = { media_id: 'other', plan_id: 'p0', fields: { fix: 'noise', tick: true } };
    const ticked = new Map([['noise', { model_id: 'nafnet_sidd_width64', strength: 1 }]]);
    const view = suggestionView(plan({ state: 'matches', applied }), context({ ticked }))!;
    expect(view.other).toEqual({ text: 'Noise was suggested for IMG_0412.jpg' });
    // Its own state is this photo's, not that one's.
    expect(view.suggested).toMatchObject({ text: 'Already matches', undo: false });
    // Un-ticked since: nothing to undo, no line.
    expect(suggestionView(plan({ applied }), context())!.other).toBeUndefined();
  });

  it('a second finding is named in the ?, not in the suggestion', () => {
    const view = suggestionView(
      plan({
        findings: [noise('strong'), jpeg('clear')],
        notes: [{ code: 'also_found', args: { defect: 'jpeg', level: 'clear' } }],
      }),
      context(),
    )!;
    expect(view.found.text).toBe('Strong noise, Clear JPEG compression');
    expect(view.found.tip).toContain('Clear JPEG compression was found too');
    expect((view.suggested as { change: string }).change).toBe(
      'Tick Noise · NAFNet SIDD Width64 · Full',
    );
  });
});
