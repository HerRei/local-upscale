import { describe, expect, it } from 'vitest';
import {
  confident,
  evidenceSentences,
  findingWords,
  suggestionView,
  type CheckDownload,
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
    expect(findingWords(noise('clear'))).toBe('Visible noise');
    expect(findingWords(noise('slight'))).toBe('slight noise');
    expect(findingWords(jpeg('strong'))).toBe('Heavy JPEG compression');
    expect(findingWords(jpeg('clear'))).toBe('Visible JPEG compression');
    expect(findingWords(jpeg('slight'))).toBe('slight JPEG compression');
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
      'ISO 6400 in the file.',
      'Noise in 8 of 9 places checked.',
      'Blocks along the 8-pixel grid in 7 of 9 places checked.',
    ]);
    expect(evidenceSentences([noise('slight')], 9)).toEqual([]);
  });

  it('without a count of places, the sentence says only how many', () => {
    expect(evidenceSentences([noise('strong')], 0)).toEqual([
      'ISO 6400 in the file.',
      'Noise in 8 places.',
    ]);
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

  it('an engine without the check says so in the words of the fix rows, with no prefix', () => {
    const view = suggestionView(
      plan({ check: 'unavailable', state: 'none', reason: { code: 'engine', args: {} } }),
      context(),
    )!;
    expect(view.found).toEqual({
      text: 'This engine cannot check photos. Update LocalSR.',
      tip: '',
    });
  });

  it('settings the check does not cover read Not offered, each in the copy words', () => {
    const offered = (code: string, args = {}) =>
      suggestionView(
        plan({ check: 'not_offered', state: 'none', reason: { code, args } }),
        context(),
      )!;
    const text = (code: string, args = {}) => offered(code, args).found.text;
    expect(text('several_photos', { count: 3 })).toBe('Not offered: 3 photos selected');
    expect(text('video')).toBe('Not offered: photos only');
    expect(text('hdr')).toBe('Not offered: HDR photo');
    expect(text('too_small', { minimum: 96 })).toBe('Not offered: under 96 px');
    expect(text('task', { task: 'restore' })).toBe('Not offered: only in Upscale & restore');
    expect(text('not_photo', { content: 'illustration' })).toBe(
      'Not offered: Content is Illustration',
    );
    expect(text('quality', { quality: 'custom' })).toBe('Not offered: only at Quick or Best');
    expect(text('size', { scale: 3 })).toBe('Not offered: not measured at 3×');
    expect(text('main_model', { model_id: 'custom' })).toBe(
      'Not offered: not measured with your own file',
    );
    expect(text('main_model', { model_id: 'nafnet_sidd_width64' })).toBe(
      'Not offered: not measured with NAFNet SIDD Width64',
    );
    expect(offered('size', { scale: 3 }).suggested).toBeUndefined();
  });

  it('every Not offered line has the same ? and nothing else has it', () => {
    const tip = suggestionView(
      plan({ check: 'not_offered', state: 'none', reason: { code: 'video', args: {} } }),
      context(),
    )!.found.tip;
    expect(tip).toBe(
      'Suggestions were measured for one photo at a time, with Content on Photo, Quality on Quick or Best, at Same size, 2× and 4×, and with the upscaler the Quality picks.',
    );
  });

  it('no photo, a photo still being read and Edit draw no rows at all', () => {
    for (const code of ['no_photo', 'not_ready', 'edit']) {
      expect(
        suggestionView(
          plan({ check: 'not_offered', state: 'none', reason: { code, args: {} } }),
          context(),
        ),
      ).toBeNull();
    }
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
    expect(view.found.tip).toBe(
      'Checked 9 places for noise and JPEG compression. Blur, low light and other damage are not checked yet.',
    );
    expect(view.suggested).toBeUndefined();
  });

  it('a finding and a plan worth it: the exact change, its cost, Use', () => {
    const view = suggestionView(plan({ download_bytes: 464_000_000 }), context())!;
    expect(view.found.text).toBe('Strong noise');
    // The ? says what the plan does, after the evidence.
    expect(view.found.tip).toBe(
      'ISO 6400 in the file. Noise in 8 of 9 places checked. Use ticks Noise with NAFNet SIDD Width64 at Full strength. Nothing else changes.',
    );
    expect(view.suggested).toMatchObject({
      change: 'Tick Noise · NAFNet SIDD Width64 · Full',
      cost: 'adds about 3 min · 464 MB download',
      use: true,
      undo: false,
    });
  });

  it('leaves out a time it cannot know, and the ? says why', () => {
    const view = suggestionView(plan(), context({ addedSeconds: undefined }))!;
    expect((view.suggested as { cost: string }).cost).toBe('');
    expect(view.found.tip).toContain(
      'No time is shown because this model has not been timed on this computer.',
    );
    const download = suggestionView(
      plan({ download_bytes: 464_000_000 }),
      context({ addedSeconds: undefined }),
    )!;
    expect((download.suggested as { cost: string }).cost).toBe('464 MB download');
  });

  it('a change that adds no time says so', () => {
    const view = suggestionView(plan(), context({ addedSeconds: 0 }))!;
    expect((view.suggested as { cost: string }).cost).toBe('no extra time');
    expect(view.found.tip).not.toContain('No time is shown');
  });

  it('a row that is ticked is changed, not ticked again; a strength shows its name', () => {
    const view = suggestionView(
      plan({ change: { fix: 'noise', model_id: 'nafnet_sidd_width64', strength: 0.7 } }),
      context({ ticked: new Map([['noise', { model_id: 'other', strength: 1 }]]) }),
    )!;
    expect((view.suggested as { change: string }).change).toBe(
      'Change Noise to NAFNet SIDD Width64 · Medium',
    );
    expect(view.found.tip).toContain(
      'Use changes Noise to NAFNet SIDD Width64 at Medium strength. Nothing else changes.',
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

  it('a finding and no plan worth it: the ? gives the reason', () => {
    const why = (code: string, quality = 'Best') =>
      suggestionView(
        plan({
          state: 'nothing_at_quality',
          change: undefined,
          reason: { code: 'no_extra_fix', args: { why: code } },
        }),
        context({ qualityName: quality }),
      )!.found.tip;
    expect(why('chance')).toContain('A fix was not likely enough to help.');
    expect(why('time', 'Quick')).toContain(
      'A fix would add more time than Quick is meant to take.',
    );
    expect(why('not_measured')).toContain('No fix was measured for this finding.');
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

  it('a second finding is named in the ?, not in the suggestion; findings join with a dot', () => {
    const view = suggestionView(
      plan({
        findings: [noise('strong'), jpeg('clear')],
        notes: [{ code: 'also_found', args: { defect: 'jpeg', level: 'clear' } }],
      }),
      context(),
    )!;
    expect(view.found.text).toBe('Strong noise · Visible JPEG compression');
    expect(view.found.tip).toContain(
      'Visible JPEG compression was found too. One fix is suggested at a time, and Noise measured better.',
    );
    expect((view.suggested as { change: string }).change).toBe(
      'Tick Noise · NAFNet SIDD Width64 · Full',
    );
  });

  it('a checked photo with no suggestion says what was not measured', () => {
    const none = (code: string, args = {}) =>
      suggestionView(
        plan({ state: 'none', change: undefined, reason: { code, args } }),
        context(),
      )!;
    expect(none('other_steps', { step: 'blur' }).suggested).toEqual({
      text: 'Not suggested: not measured with Blur',
      undo: false,
    });
    expect(none('other_steps', { step: 'faces' }).suggested).toMatchObject({
      text: 'Not suggested: not measured with Faces',
    });
    expect(none('other_steps', {}).suggested).toMatchObject({
      text: 'Not suggested: not measured with another step',
    });
    expect(none('two_fixes', { fixes: ['noise', 'jpeg'] }).suggested).toMatchObject({
      text: 'Not suggested: not measured with two fixes',
    });
    expect(
      none('upscaler_not_measured', { model_id: 'nafnet_sidd_width64' }).suggested,
    ).toMatchObject({ text: 'Not suggested: not measured with NAFNet SIDD Width64' });
    expect(none('size', { scale: 3 }).suggested).toMatchObject({
      text: 'Not suggested: not measured at 3×',
    });
    expect(none('busy').suggested).toEqual({
      text: 'Available when the job finishes.',
      undo: false,
    });
    // The ? names the rule, except while the job runs.
    const rule =
      'A suggestion is made with at most one fix ticked, no other step, and the upscaler Best picks.';
    expect(none('two_fixes').found.tip).toContain(rule);
    expect(none('size', { scale: 3 }).found.tip).toContain(rule);
    expect(none('busy').found.tip).not.toContain(rule);
  });
});

describe("the check's model is missing (section 6)", () => {
  const missing = (download?: CheckDownload, check: AutopilotPlan['check'] = 'model_missing') =>
    suggestionView(
      plan({
        check,
        state: 'none',
        download_bytes: 9_000_000,
        reason: { code: 'model_missing', args: { model_id: 'localsr_diagnosis_v1' } },
      }),
      context({ download }),
    )!.found;

  it('offers the download in the check button', () => {
    expect(missing().action).toEqual({
      kind: 'download',
      label: 'Check this photo · 9 MB download',
    });
  });

  it('waiting, downloading and verifying', () => {
    expect(missing({ phase: 'waiting' })).toMatchObject({
      text: 'Waiting to download…',
      action: { kind: 'cancel', label: 'Cancel' },
    });
    expect(missing({ phase: 'downloading', percent: 42 })).toMatchObject({
      text: 'Downloading the check… 42 %',
      action: { kind: 'cancel', label: 'Cancel' },
    });
    const verifying = missing({ phase: 'verifying' });
    expect(verifying.text).toBe('Verifying…');
    expect(verifying.action).toBeUndefined();
  });

  it('done: the photo is being checked, with no button, also before the plan says so', () => {
    for (const check of ['model_missing', 'not_checked'] as const) {
      const found = missing({ phase: 'done' }, check);
      expect(found.text).toBe('Checking this photo…');
      expect(found.action).toBeUndefined();
    }
  });

  it("failed: says so with Try again, and keeps the download's own message as its title", () => {
    expect(
      missing({ phase: 'failed', message: 'The model server did not deliver this model.' }),
    ).toMatchObject({
      text: 'Could not download the check.',
      action: { kind: 'retry_download', label: 'Try again' },
      title: 'The model server did not deliver this model.',
    });
  });

  it('a failed check keeps its technical message as the title', () => {
    const view = suggestionView(
      plan({
        check: 'failed',
        state: 'none',
        reason: { code: 'failed', args: { message: 'The check stopped.' } },
      }),
      context(),
    )!;
    expect(view.found.title).toBe('The check stopped.');
  });
});
