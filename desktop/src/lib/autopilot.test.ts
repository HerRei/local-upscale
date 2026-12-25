import { describe, expect, it } from 'vitest';
import {
  CHANGED_SENTENCE,
  carriesOn,
  confident,
  evidenceSentences,
  findingWords,
  offerRows,
  runUse,
  sameChange,
  strongestPlace,
  suggestedEntries,
  suggestionHolds,
  suggestionView,
  type CheckDownload,
  type SuggestionContext,
} from './autopilot';
import type { PatchPlanEntry } from './previewPatch';
import type { AutopilotFinding, AutopilotPlan, PatchStep } from './types';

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
  it('shows a Strict upscaler with no confident defects', () => {
    const view = suggestionView(
      plan({
        findings: [noise('none')],
        reason: { code: 'recipe', args: {} },
        change: {
          fix: '',
          model_id: '',
          strength: 0,
          look: 'strict',
          upscaler_model_id: 'hat_s_x4',
        },
      }),
      context(),
    );
    expect(view?.suggested).toMatchObject({ change: 'Upscaler: hat_s_x4', use: true });
  });

  it('shows temporal denoise when the only reading is strong, unsure video noise', () => {
    const view = suggestionView(
      plan({
        findings: [noise('strong', false)],
        reason: { code: 'recipe', args: {} },
        change: { fix: '', model_id: '', strength: 0, steps: [{ step: 'temporal_denoise' }] },
      }),
      context({ isVideo: true }),
    );
    expect(view?.found.text).toMatch(/strong noise/i);
    expect(view?.suggested).toMatchObject({ change: 'Tick Temporal denoise', use: true });
  });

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
    expect(text('video')).toBe('Not offered: not a photo or a video');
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
      'Suggestions are calibrated with Content on Photo, Illustration, Film or Old video, Preset on Quick or Best, and Size on Same, 2×, or 4×.',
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
      'Checked 9 places for noise and compression, and the whole photo for blur, low light and halos; none was clear enough to act on.',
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

  it('leaves out an unknown time without a misleading explanation', () => {
    const view = suggestionView(plan(), context({ addedSeconds: undefined }))!;
    expect((view.suggested as { cost: string }).cost).toBe('');
    expect(view.found.tip).not.toContain('No time is shown');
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
      text: 'Downloading the check model… 42%',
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
      text: 'Could not download the check model.',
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

describe('suggestion preview comparison (W3.8)', () => {
  it('the strongest place is the highest noise for a Noise suggestion and the highest jpeg for a JPEG one', () => {
    const regions = [
      { x: 100, y: 200, size: 224, noise: 0.3, jpeg: 0.9 },
      { x: 800, y: 400, size: 224, noise: 0.85, jpeg: 0.2 },
    ];
    expect(strongestPlace(regions, 'noise')).toEqual({ x: 912, y: 512 });
    expect(strongestPlace(regions, 'jpeg')).toEqual({ x: 212, y: 312 });
  });

  it('no regions gives no place', () => {
    expect(strongestPlace([], 'noise')).toBeNull();
    expect(strongestPlace([], 'jpeg')).toBeNull();
  });

  it('a new plan id with the same change carries on and another strength does not', () => {
    const change = { fix: 'noise' as const, model_id: 'nafnet_sidd_width64', strength: 0.7 };
    expect(sameChange(change, { ...change, strength: 0.704 })).toBe(true);
    expect(sameChange(change, { ...change, strength: 0.5 })).toBe(false);

    const previewed = { mediaId: 'a', change };
    expect(
      carriesOn(previewed, plan({ plan_id: 'p2', change: { ...change, strength: 0.702 } })),
    ).toBe(true);
    expect(
      carriesOn(previewed, plan({ plan_id: 'p2', change: { ...change, strength: 0.5 } })),
    ).toBe(false);
    expect(carriesOn(previewed, plan({ media_id: 'other', change }))).toBe(false);
    expect(carriesOn(previewed, plan({ state: 'matches', change }))).toBe(false);
    expect(carriesOn(previewed, undefined)).toBe(false);
  });

  it("B's chips add fixes by registry order and follow the host's steps once reported", () => {
    const entriesA: PatchPlanEntry[] = [
      { name: 'Low light', key: 'lowlight', modelId: 'cidnet' },
      { name: 'Noise', key: 'noise', modelId: 'old_noise' },
      { name: '4×', key: 'upscale', modelId: 'span_x4' },
    ];
    const jpegChange = { fix: 'jpeg' as const, model_id: 'fbcnn_color', strength: 1 };
    // Before host reports: JPEG artifacts (order 20) sits before Noise (order 30).
    expect(suggestedEntries(entriesA, undefined, jpegChange, 'FBCNN Color')).toEqual([
      { name: 'Low light', key: 'lowlight', modelId: 'cidnet' },
      { name: 'JPEG artifacts', modelName: 'FBCNN Color', key: 'jpeg', modelId: 'fbcnn_color' },
      { name: 'Noise', key: 'noise', modelId: 'old_noise' },
      { name: '4×', key: 'upscale', modelId: 'span_x4' },
    ]);

    // Noise (order 30) added after JPEG (order 20) and before Colour (order 40).
    const withJpegAndColour: PatchPlanEntry[] = [
      { name: 'JPEG', key: 'jpeg', modelId: 'fbcnn_color' },
      { name: 'Colour', key: 'colour', modelId: 'ddcolor' },
      { name: '4×', key: 'upscale', modelId: 'span_x4' },
    ];
    const noiseChange = { fix: 'noise' as const, model_id: 'nafnet_sidd_width64', strength: 1 };
    expect(
      suggestedEntries(withJpegAndColour, undefined, noiseChange, 'NAFNet SIDD Width64').map(
        (entry) => entry.name,
      ),
    ).toEqual(['JPEG', 'Noise', 'Colour', '4×']);

    // Once the host reports slot b's steps, their order wins and matching keys keep side A's names.
    const stepsB: PatchStep[] = [
      {
        kind: 'deblock',
        fix: 'jpeg',
        model_id: 'fbcnn_color',
        state: 'done',
        url: '',
        width: 0,
        height: 0,
        seconds: 1,
        note: '',
      },
      {
        kind: 'restore',
        fix: 'noise',
        model_id: 'nafnet_sidd_width64',
        state: 'waiting',
        url: '',
        width: 0,
        height: 0,
        seconds: 0,
        note: '',
      },
      {
        kind: 'upscale',
        fix: '',
        model_id: 'span_x4',
        state: 'waiting',
        url: '',
        width: 0,
        height: 0,
        seconds: 0,
        note: '',
      },
    ];
    expect(suggestedEntries(withJpegAndColour, stepsB, noiseChange, 'NAFNet SIDD Width64')).toEqual(
      [
        { name: 'JPEG', key: 'jpeg', modelId: 'fbcnn_color' },
        {
          name: 'Noise',
          modelName: 'NAFNet SIDD Width64',
          needsPanel: undefined,
          key: 'noise',
          modelId: 'nafnet_sidd_width64',
        },
        { name: '4×', key: 'upscale', modelId: 'span_x4' },
      ],
    );
  });

  it('a changed model keeps the chip count', () => {
    const entriesA: PatchPlanEntry[] = [
      { name: 'JPEG', key: 'jpeg', modelId: 'old_jpeg', modelName: 'Old JPEG' },
      { name: '4×', key: 'upscale', modelId: 'span_x4' },
    ];
    const change = { fix: 'jpeg' as const, model_id: 'fbcnn_color', strength: 0.7 };
    const entriesB = suggestedEntries(entriesA, undefined, change, 'FBCNN Color');
    expect(entriesB).toHaveLength(2);
    expect(entriesB[0]).toEqual({
      name: 'JPEG',
      key: 'jpeg',
      modelId: 'fbcnn_color',
      modelName: 'FBCNN Color',
    });
  });

  it('Found ? adds the Preview sentence only when state is suggest and preview is offered', () => {
    const withPreview = suggestionView(plan(), context({ previewOffered: true }))!;
    expect(withPreview.found.tip).toContain(
      'Nothing else changes. Preview shows a square of the photo with and without it.',
    );
    const matches = suggestionView(plan({ state: 'matches' }), context({ previewOffered: true }))!;
    expect(matches.found.tip).not.toContain('Preview shows a square');
  });

  it('runUse classifies success, CHANGED refusal, and other failures', async () => {
    expect(await runUse(async () => {}, 'p1')).toEqual({ ok: true });
    expect(
      await runUse(async () => {
        throw new Error(CHANGED_SENTENCE);
      }, 'p1'),
    ).toEqual({ ok: false, refused: true, message: CHANGED_SENTENCE });
    expect(
      await runUse(async () => {
        throw new Error('The settings file is locked.');
      }, 'p1'),
    ).toEqual({ ok: false, refused: false, message: 'The settings file is locked.' });
  });
});

describe('full 0.7.0 multi-field recipes (photo and video)', () => {
  const names: Record<string, string> = {
    nafnet_sidd_width64: 'NAFNet SIDD Width64',
    fbcnn_color: 'FBCNN Color',
    localsr_film_m_x4_v1: 'LocalSR Film M',
    localsr_illus_m_x4_v1: 'LocalSR Illustration M',
    localsr_old_video_m_x4_v1: 'LocalSR Old Video M',
  };
  const recipeContext = (fields: Partial<SuggestionContext> = {}): SuggestionContext =>
    context({
      modelName: (id) => names[id] ?? id,
      ...fields,
    });

  it('guesses Film still, reports face count, chooses 2x scale, and keeps film grain', () => {
    const view = suggestionView(
      plan({
        findings: [
          {
            defect: 'content',
            level: 'strong',
            severity: 0.85,
            sure: true,
            evidence: { kind: 'film', monochrome: false },
          },
          {
            defect: 'upscale',
            level: 'clear',
            severity: 0.5,
            sure: true,
            evidence: { scale: 2, reason: 'sd', already_upscaled: false },
          },
          {
            defect: 'faces',
            level: 'clear',
            severity: 0.65,
            sure: true,
            evidence: { count: 1, min_face_px: 88, needs_restore: true },
          },
          noise('strong'),
        ],
        change: {
          fix: '',
          model_id: '',
          strength: 0,
          content: 'film',
          output_scale: 2,
          upscaler_model_id: 'localsr_film_m_x4_v1',
          fixes: [],
          steps: [{ step: 'faces', model_id: 'localsr_faces_x1', params: { strength: 0.7 } }],
        },
        reason: { code: 'recipe', args: { content: 'film', scale: 2 } },
        notes: [{ code: 'film_grain_kept', args: {} }],
      }),
      recipeContext(),
    )!;
    expect(view.found.text).toBe('Film still · 1 face (small) · Film grain (kept)');
    expect(view.found.tip).toContain(
      'Film grain was kept instead of smoothed out as digital noise.',
    );
    expect(view.found.tip).toContain('1 face detected (smallest 88 px)');
    expect(view.suggested).toMatchObject({
      change: 'Content: Film still · Size: 2× · LocalSR Film M · Tick Faces · Medium',
      use: true,
      undo: false,
    });
  });

  it('detects already-upscaled photos with no faces and recommends Same size', () => {
    const view = suggestionView(
      plan({
        findings: [
          {
            defect: 'content',
            level: 'strong',
            severity: 0.9,
            sure: true,
            evidence: { kind: 'photo', monochrome: true, tone: 'bw' },
          },
          {
            defect: 'upscale',
            level: 'none',
            severity: 0.0,
            sure: true,
            evidence: { scale: 1, reason: 'already_upscaled', already_upscaled: true },
          },
          {
            defect: 'faces',
            level: 'none',
            severity: 0.0,
            sure: true,
            evidence: { count: 0 },
          },
          noise('strong'),
        ],
        change: {
          fix: 'noise',
          model_id: 'nafnet_sidd_width64',
          strength: 1,
          output_scale: 1,
          fixes: [{ fix: 'noise', model_id: 'nafnet_sidd_width64', strength: 1 }],
          steps: [],
        },
        reason: { code: 'recipe', args: { content: 'photo', scale: 1 } },
        notes: [{ code: 'colour_offer', args: {} }],
      }),
      recipeContext(),
    )!;
    expect(view.found.text).toBe('Photo (B&W) · No faces · Already upscaled · Strong noise');
    expect(view.found.tip).toContain(
      'already enlarged, so Same size avoids sharpening artefacts twice',
    );
    expect(view.found.tip).not.toContain(
      'Black-and-white input: tick Colour if you want colourisation.',
    );
    expect(view.suggested).toMatchObject({
      change: 'Size: Same · Tick Noise · NAFNet SIDD Width64 · Full',
      use: true,
    });
  });

  it('says clearly when a checked video or photo has no issues to fix and explains Video AI mode', () => {
    const cleanVideo = suggestionView(
      plan({
        state: 'none',
        change: undefined,
        findings: [
          {
            defect: 'content',
            level: 'none',
            severity: 0,
            sure: true,
            evidence: { kind: 'photo', monochrome: false, media: 'video' },
          },
          {
            defect: 'upscale',
            level: 'none',
            severity: 0,
            sure: true,
            evidence: { scale: 1, reason: 'already_upscaled', already_upscaled: true },
          },
          {
            defect: 'faces',
            level: 'none',
            severity: 0,
            sure: true,
            evidence: { count: 0 },
          },
        ],
        reason: { code: 'no_confident_finding', args: {} },
      }),
      recipeContext({ isVideo: true }),
    )!;
    expect(cleanVideo.found.text).toBe('Video · No faces · Already upscaled');
    expect(cleanVideo.suggested).toEqual({
      text: 'No issues found in this video. No cleanup fixes needed.',
      undo: false,
    });

    const videoAiNotOffered = suggestionView(
      plan({
        check: 'not_offered',
        state: 'none',
        reason: { code: 'main_model', args: { model_id: 'flashvsr_v11' } },
      }),
      recipeContext({
        isVideo: true,
        modelName: (id) => (id === 'flashvsr_v11' ? 'FlashVSR v1.1' : id),
      }),
    )!;
    expect(videoAiNotOffered.found.text).toBe(
      'Not offered: switch Method to Per frame to inspect (FlashVSR v1.1 runs its own full-clip pipeline)',
    );
  });

  it('uses video wording and describes Old video scan, flicker, and camera shake', () => {
    const notChecked = suggestionView(
      plan({ check: 'not_checked', state: 'none' }),
      recipeContext({ isVideo: true }),
    )!;
    expect(notChecked.found.action).toEqual({ kind: 'check', label: 'Check this video' });

    const checking = suggestionView(
      plan({ check: 'checking', state: 'none' }),
      recipeContext({ isVideo: true }),
    )!;
    expect(checking.found.text).toBe('Checking this video…');

    const checked = suggestionView(
      plan({
        findings: [
          {
            defect: 'content',
            level: 'strong',
            severity: 0.88,
            sure: true,
            evidence: { kind: 'old_video', subkind: 'interlaced' },
          },
          {
            defect: 'upscale',
            level: 'clear',
            severity: 0.5,
            sure: true,
            evidence: { scale: 2, reason: 'sd', already_upscaled: false },
          },
          {
            defect: 'faces',
            level: 'clear',
            severity: 0.6,
            sure: true,
            evidence: { count: 2, min_face_px: 72, needs_restore: true },
          },
          {
            defect: 'scan',
            level: 'strong',
            severity: 0.9,
            sure: true,
            evidence: { mode: 'interlaced', parity: 'tff' },
          },
          {
            defect: 'flicker',
            level: 'clear',
            severity: 0.62,
            sure: true,
            evidence: {},
          },
          {
            defect: 'shake',
            level: 'clear',
            severity: 0.58,
            sure: true,
            evidence: {},
          },
        ],
        change: {
          fix: '',
          model_id: '',
          strength: 0,
          content: 'old_video',
          output_scale: 2,
          upscaler_model_id: 'localsr_old_video_m_x4_v1',
          fixes: [],
          steps: [
            { step: 'faces', model_id: 'localsr_faces_x1', params: { strength: 0.7 } },
            { step: 'deinterlace', params: { mode: 'frame', parity: 'tff' } },
            { step: 'stabilise', params: { smoothing: 'medium' } },
          ],
          video_deflicker: true,
        },
        reason: { code: 'recipe', args: { content: 'old_video', scale: 2 } },
      }),
      recipeContext({ isVideo: true }),
    )!;
    expect(checked.found.text).toBe(
      'Old video (interlaced) · 2 faces (small) · Interlaced fields · Brightness flicker · Camera shake',
    );
    expect(checked.suggested).toMatchObject({
      change:
        'Content: Old video · Size: 2× · LocalSR Old Video M · Tick Faces · Medium · Scan: Deinterlace · Tick Stabilise (medium) · Tick De-flicker',
      use: true,
    });
  });

  it('retains the applied card wording for More detail and preserves 1x upscaler entries in preview', () => {
    const applied = suggestionView(
      plan({
        state: 'matches',
        applied: { media_id: 'a', plan_id: 'md1', kind: 'more_detail', fields: {} },
      }),
      recipeContext(),
    )!;
    expect(applied.found.text).toBe('More detail in use · redraws fine detail');
    expect(applied.suggested).toEqual({
      text: 'More detail in use · redraws fine detail',
      undo: true,
    });

    const entriesA: PatchPlanEntry[] = [
      { name: '4×', key: 'upscale', modelId: 'realplksr_nomoswebphoto_x4' },
    ];
    const sameSizeChange = {
      fix: '',
      model_id: '',
      strength: 1,
      output_scale: 1,
      upscaler_model_id: 'kandinsky_imagesr_2_q8',
    };
    const entriesB = suggestedEntries(entriesA, undefined, sameSizeChange, undefined, (id) =>
      id === 'kandinsky_imagesr_2_q8' ? 'Kandinsky ImageSR 2.0 Q8' : id,
    );
    expect(entriesB).toEqual([
      {
        name: 'Upscale Same',
        modelName: 'Kandinsky ImageSR 2.0 Q8',
        key: 'upscale',
        modelId: 'kandinsky_imagesr_2_q8',
      },
    ]);
  });

  it('suggestionHolds matches single-fix and multi-fix applied fields only for the selected photo', () => {
    const selection = { fix: 'noise' as const, model_id: 'nafnet_sidd_width64' };

    expect(suggestionHolds(selection, undefined, 'a')).toBe(false);
    expect(
      suggestionHolds(
        selection,
        { media_id: 'a', plan_id: 'p1', fields: { fix: 'noise', model_id: 'nafnet_sidd_width64' } },
        undefined,
      ),
    ).toBe(false);
    expect(
      suggestionHolds(
        selection,
        { media_id: 'b', plan_id: 'p1', fields: { fix: 'noise', model_id: 'nafnet_sidd_width64' } },
        'a',
      ),
    ).toBe(false);

    // Direct single-fix match.
    expect(
      suggestionHolds(
        selection,
        { media_id: 'a', plan_id: 'p1', fields: { fix: 'noise', model_id: 'nafnet_sidd_width64' } },
        'a',
      ),
    ).toBe(true);
    expect(
      suggestionHolds(
        selection,
        { media_id: 'a', plan_id: 'p1', fields: { fix: 'noise', model_id: 'other_model' } },
        'a',
      ),
    ).toBe(false);

    // Multi-fix array match, ignoring malformed entries.
    expect(
      suggestionHolds(
        selection,
        {
          media_id: 'a',
          plan_id: 'p1',
          fields: {
            fixes: [
              null,
              'bad',
              { fix: 'blur', model_id: 'nafnet_gopro' },
              { fix: 'noise', model_id: 'nafnet_sidd_width64' },
            ],
          },
        },
        'a',
      ),
    ).toBe(true);
    expect(
      suggestionHolds(
        { fix: 'jpeg', model_id: 'scunet' },
        {
          media_id: 'a',
          plan_id: 'p1',
          fields: { fixes: [{ fix: 'noise', model_id: 'nafnet_sidd_width64' }] },
        },
        'a',
      ),
    ).toBe(false);
  });

  it('a suggestion never names a coming-soon model', () => {
    const models = [
      { model_id: 'nafnet_sidd_width64', availability: 'available' as const },
      { model_id: 'soon_noise_v2', availability: 'coming_soon' as const },
      { model_id: 'soon_upscaler_v2', availability: 'coming_soon' as const },
      { model_id: 'localsr_text_v3', availability: 'coming_soon' as const },
    ];
    const withModels = context({
      models,
      modelName: (id) => (id === 'soon_noise_v2' ? 'LocalSR Noise v2' : id),
    });

    const single = suggestionView(
      plan({ change: { fix: 'noise', model_id: 'soon_noise_v2', strength: 1 } }),
      withModels,
    );
    expect(single?.suggested).toBeUndefined();

    const multiUpscaler = suggestionView(
      plan({
        reason: { code: 'recipe', args: {} },
        change: {
          fix: '',
          model_id: '',
          strength: 0,
          upscaler_model_id: 'soon_upscaler_v2',
          output_scale: 4,
        },
      }),
      withModels,
    );
    expect(multiUpscaler?.suggested).toBeUndefined();

    const multiStep = suggestionView(
      plan({
        reason: { code: 'recipe', args: {} },
        change: {
          fix: '',
          model_id: '',
          strength: 0,
          steps: [{ step: 'text', model_id: 'localsr_text_v3' }],
        },
      }),
      withModels,
    );
    expect(multiStep?.suggested).toBeUndefined();

    // Available models still suggest normally.
    const normal = suggestionView(plan(), withModels);
    expect(normal?.suggested).toMatchObject({
      change: 'Tick Noise · nafnet_sidd_width64 · Full',
      use: true,
    });
  });

  it('is not offered for Astro content with the astro message and existing tip', () => {
    const astro = suggestionView(
      plan({
        check: 'not_offered',
        state: 'none',
        reason: { code: 'not_photo', args: { content: 'astro' } },
      }),
      recipeContext(),
    )!;
    expect(astro.found.text).toBe('Not offered: astro photos are not checked');
    expect(astro.found.tip).toContain('Suggestions are calibrated');
  });

  it('offers are listed in a fixed order and leave out ticked rows', () => {
    const withOffers = plan({
      offers: [
        { step: 'dereflect', code: 'glass', args: {} },
        { step: 'repair', code: 'marks_found', args: { count: 14 } },
        { step: 'colour', code: 'monochrome', args: {} },
      ],
    });
    const rows = offerRows(withOffers, {
      ...recipeContext(),
      features: ['image_repair', 'image_dereflect'],
      colourModelName: 'DDColor',
      dereflectModelName: 'WindowSeat · Medium',
    });
    expect(rows.map((entry) => entry.step)).toEqual(['colour', 'repair', 'dereflect']);
    expect(rows.map((entry) => entry.label)).toEqual([
      'Colour · black-and-white photo',
      'Dust & scratches · 14 marks',
      'Reflections · looks taken through glass',
    ]);
    expect(rows.map((entry) => entry.defaultValue)).toEqual([
      'DDColor',
      '14 marks',
      'WindowSeat · Medium',
    ]);
    expect(rows.map((entry) => entry.title)).toEqual([
      "Colours are the model's guess.",
      'The found marks are painted for you. Check them before you start.',
      'Slow, and needs the editing runtime.',
    ]);

    const singular = offerRows(
      plan({ offers: [{ step: 'repair', code: 'marks_found', args: { count: 1 } }] }),
      { ...recipeContext(), features: ['image_repair'] },
    );
    expect(singular[0]?.label).toBe('Dust & scratches · 1 mark');
    expect(singular[0]?.defaultValue).toBe('1 mark');

    const filtered = offerRows(withOffers, {
      ...recipeContext({
        ticked: new Map([['colour', { model_id: 'ddcolor', strength: 1 }]]),
        tickedSteps: new Set(['repair']),
      }),
      features: ['image_repair', 'image_dereflect'],
      colourModelName: 'DDColor',
      dereflectModelName: 'WindowSeat · Medium',
    });
    expect(filtered.map((entry) => entry.step)).toEqual(['dereflect']);

    const missingCapabilities = offerRows(withOffers, {
      ...recipeContext(),
      features: [],
      colourModelName: null,
      dereflectModelName: null,
    });
    expect(missingCapabilities).toEqual([]);
  });

  it('the colour sentence is no longer in the tip', () => {
    const view = suggestionView(
      plan({
        findings: [
          {
            defect: 'content',
            level: 'none',
            severity: 0,
            sure: true,
            evidence: { kind: 'photo', monochrome: true, tone: 'neutral' },
          },
          noise('strong'),
        ],
        reason: { code: 'recipe', args: { content: 'photo', scale: 4 } },
        notes: [{ code: 'colour_offer', args: {} }],
        offers: [{ step: 'colour', code: 'monochrome', args: {} }],
      }),
      recipeContext(),
    )!;
    expect(view.found.tip).not.toContain(
      'Black-and-white input: tick Colour if you want colourisation.',
    );
  });
});
