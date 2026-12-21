// @vitest-environment jsdom
import { cleanup, render } from '@testing-library/svelte';
import { tick } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import CreativityRow from './CreativityRow.svelte';
import Dialog from './Dialog.svelte';
import EditComposer from './EditComposer.svelte';
import ImproveEstimate from './ImproveEstimate.svelte';
import NameField from './NameField.svelte';
import OutputSheet from './OutputSheet.svelte';
import PromptExamples from './PromptExamples.svelte';
import RunSettings from './RunSettings.svelte';
import SaveToField from './SaveToField.svelte';
import TargetSize from './TargetSize.svelte';
import VideoMemory from './VideoMemory.svelte';
import VideoTuning from './VideoTuning.svelte';
import WhyPlan from './WhyPlan.svelte';
import { contentDisplayName, evidenceSentences } from './lib/autopilot';
import { guessContentFromMetadata } from './lib/contentGuess';
import { demoSnapshot } from './lib/demo';
import { DownloadRun } from './lib/downloadSummary';
import { referenceNote, referenceToolTip } from './lib/editReferences';
import { explainPlan } from './lib/explainPlan';
import { formatEta } from './lib/eta-display';
import { resetLocaleForTests, setLocalePreference } from './lib/i18n';
import { stepLabel } from './lib/jobSteps';
import { scopeLabel } from './lib/ownSettings';
import { interpolationLabel } from './lib/plan';
import { PROMPT_EXAMPLES } from './lib/promptExamples';
import { addLabels, queueSummary, skippedNote } from './lib/queueRun';
import { formatRefusal } from './lib/refusals';
import { preparingNote } from './lib/startReasons';
import { batchFailureTitle, translateRuntimeTitle } from './lib/statusText';
import { targetProblem } from './lib/targetSize';
import { timeText } from './lib/timeText';
import type { AutopilotPlan, MediaItem, UiSettings } from './lib/types';

const PSEUDO_RE = /\[[^\]]+\]/;

function makeSettings(overrides: Partial<UiSettings> = {}): UiSettings {
  return {
    ...demoSnapshot().settings,
    task: 'upscale',
    video_task: 'upscale',
    quality: 'quick',
    content: 'photo',
    output_scale: 4,
    output_format: 'png',
    output_location: 'folder',
    output_directory: '/tmp/out',
    output_name_pattern: '',
    fix_stages: [],
    step_stages: [],
    target_size: null,
    ...overrides,
  };
}

function makeMedia(overrides: Partial<MediaItem> = {}): MediaItem {
  return {
    ...demoSnapshot().media[0],
    id: 'm1',
    path: '/photos/Lake.jpg',
    name: 'Lake.jpg',
    kind: 'image',
    width: 1600,
    height: 1067,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    probe_status: 'ready',
    error: '',
    selected: true,
    ...overrides,
  };
}

function makeAutopilotPlan(): AutopilotPlan {
  return {
    plan_id: 'p1',
    media_id: 'm1',
    quality: 'quick',
    data_version: '1',
    measured: true,
    check: 'checked',
    state: 'suggest',
    reason: { code: '', args: {} },
    notes: [],
    added_cost: 0,
    download_bytes: 0,
    regions: [],
    findings: [
      {
        defect: 'noise',
        level: 'strong',
        severity: 0.9,
        sure: true,
        evidence: { iso: 6400, crops_over: 4 },
      },
    ],
    explain: [
      {
        element: 'fix:noise',
        action: 'add',
        chosen: 'scunet-1x',
        because: [{ code: 'found', args: { defect: 'noise', level: 'strong' } }],
        rejected: [],
      },
    ],
  };
}

describe('Lane E i18n extraction', () => {
  beforeEach(() => {
    resetLocaleForTests();
    window.localStorage.setItem('localsr.i18n.pseudo', '1');
    setLocalePreference('pseudo');
  });

  afterEach(() => {
    cleanup();
    resetLocaleForTests();
    window.localStorage.clear();
  });

  it('localizes Enhance inspector, Output, Edit, Video, and Estimate Svelte components', async () => {
    const base = demoSnapshot();
    const settings = makeSettings();
    const caps = base.capabilities;
    const photo = makeMedia();

    const creativity = render(CreativityRow, {
      props: {
        value: 3,
        canSee: true,
        onChange: vi.fn(),
        onSee: vi.fn(),
        radioGroupKeydown: vi.fn(),
      },
    });
    expect(creativity.container.textContent).toMatch(PSEUDO_RE);
    expect(creativity.container.textContent).not.toContain('Creativity');
    expect(creativity.container.textContent).not.toContain('See it on this photo');
    creativity.unmount();

    const saveTo = render(SaveToField, {
      props: {
        outputDirectory: '/tmp/out',
        chooseOutput: vi.fn(async () => undefined),
        settings,
        updateSettings: vi.fn(),
      },
    });
    expect(saveTo.container.textContent).not.toContain('Save to');
    expect(saveTo.container.textContent).not.toContain('Next to each original');
    expect(saveTo.container.textContent).not.toContain('Choose…');
    saveTo.unmount();

    const nameField = render(NameField, {
      props: {
        settings,
        updateSettings: vi.fn(),
        mediaId: 'm1',
      },
    });
    expect(nameField.container.textContent).not.toContain('File name');
    expect(nameField.container.textContent).not.toContain('Change…');
    nameField.unmount();

    const target = render(TargetSize, {
      props: {
        setting: { kind: 'long_edge', pixels: 2400 },
        format: 'png',
        photos: [[1600, 1067]],
        commit: vi.fn(),
      },
    });
    expect(target.container.textContent).not.toContain('Long edge');
    expect(target.container.textContent).not.toContain('Print size');
    target.unmount();

    const outputSheet = render(OutputSheet, {
      props: {
        settings,
        selectedMedia: photo,
        capabilities: caps,
        updateSettings: vi.fn(),
        chooseOutput: vi.fn(async () => undefined),
      },
    });
    expect(outputSheet.container.textContent).not.toContain('Save to');
    expect(outputSheet.container.textContent).not.toContain('Format');
    outputSheet.unmount();

    const runSettings = render(RunSettings, {
      props: {
        settings,
        selectedModel: undefined,
        capabilities: caps,
        usingTemporalVideo: false,
        updateSettings: vi.fn(),
        refreshCapabilities: vi.fn(async () => true),
      },
    });
    expect(runSettings.container.textContent).not.toContain('Hardware');
    expect(runSettings.container.textContent).not.toContain('Low priority');
    runSettings.unmount();

    const videoMem = render(VideoMemory, {
      props: {
        lowMemory: true,
        device: caps.devices[0],
        model: { engine_kind: 'flashvsr', temporal_window: 16, temporal_overlap: 4 },
      },
    });
    expect(videoMem.container.textContent).not.toContain('Automatic memory management');
    videoMem.unmount();

    const videoTuning = render(VideoTuning, {
      props: {
        primaryParams: { vsr_auto: false },
        onChange: vi.fn(),
      },
    });
    expect(videoTuning.container.textContent).not.toContain('Automatic');
    expect(videoTuning.container.textContent).not.toContain('By hand');
    videoTuning.unmount();

    const improve = render(ImproveEstimate, {
      props: {
        estimate: {
          seconds: 12,
          low: 9,
          high: 16,
          source: 'catalog',
          measured_at: null,
          parts: [],
          improve: { models: 1, of: 1, seconds: 5 },
        },
        scope: { kind: 'model', model_id: 'span-4x', device: 'mps' },
        progress: undefined,
      },
    });
    expect(improve.container.textContent).not.toContain('Measure on this device');
    improve.unmount();

    const composer = render(EditComposer, {
      props: {
        value: '',
        features: ['edit_mask', 'edit_references'],
        photo,
        limit: 2,
      },
    });
    const ta = composer.container.querySelector('textarea');
    expect(ta?.getAttribute('placeholder') ?? '').toMatch(PSEUDO_RE);
    expect(ta?.getAttribute('placeholder') ?? '').not.toContain('Describe');
    composer.unmount();

    const promptEx = render(PromptExamples, {
      props: {
        examples: PROMPT_EXAMPLES,
        textarea: undefined,
        value: '',
        onClose: vi.fn(),
      },
    });
    expect(promptEx.container.textContent).not.toContain('All');
    promptEx.unmount();

    const whyPlan = render(WhyPlan, {
      props: {
        plan: makeAutopilotPlan(),
        modelName: (id) => id,
      },
    });
    expect(whyPlan.container.textContent).not.toContain('Why this plan');
    whyPlan.unmount();

    const dialog = render(Dialog, {
      props: {
        variant: 'sheet',
        titleId: 'test-dialog-title',
        title: 'Test',
        showCloseButton: true,
        onClose: vi.fn(),
      },
    });
    const closeBtn = dialog.container.querySelector('button.close');
    expect(closeBtn?.getAttribute('aria-label') ?? '').toMatch(PSEUDO_RE);
    expect(closeBtn?.getAttribute('aria-label')).not.toBe('Close');
    dialog.unmount();
  });

  it('localizes Lane E helper modules under pseudo locale', () => {
    const base = demoSnapshot();

    expect(interpolationLabel('x2')).toMatch(PSEUDO_RE);
    expect(interpolationLabel('x2')).not.toBe('Interpolate 2×');

    expect(scopeLabel('image', false).all).toMatch(PSEUDO_RE);
    expect(scopeLabel('image', false).all).not.toBe('All photos');

    expect(addLabels(3, 3, true).rest).toMatch(PSEUDO_RE);
    expect(addLabels(3, 3, true).rest).not.toBe('Add all 3');

    const guess = guessContentFromMetadata(
      makeMedia({ name: 'nebula.fits', path: '/tmp/nebula.fits' }),
      { astroAvailable: true },
    );
    expect(guess.reason).toMatch(PSEUDO_RE);
    expect(guess.reason).not.toBe('FITS astronomy file');

    const refusal = formatRefusal({
      kind: 'gpu_too_small',
      model: 'SeedVR2 3B',
      neededBytes: 12 * 1024 ** 3,
      cardBytes: 8 * 1024 ** 3,
      alternative: 'SPAN ×4',
    });
    expect(refusal.message).toMatch(PSEUDO_RE);
    expect(refusal.message).toContain('SeedVR2 3B');
    expect(refusal.message).toContain('SPAN ×4');

    const refNote = referenceNote([], 0);
    expect(refNote).toBeNull();
    const refTip = referenceToolTip(undefined, [], 0);
    expect(refTip).toMatch(PSEUDO_RE);

    const stepLbl = stepLabel(
      [
        {
          kind: 'audio_denoise',
          fix: '',
          state: 'running',
          model_id: 'audio-1',
          note: '',
          preview_url: '',
          kept: false,
        },
        {
          kind: 'upscale',
          fix: '',
          state: 'waiting',
          model_id: 'span-4x',
          note: '',
          preview_url: '',
          kept: false,
        },
      ],
      makeSettings(),
      true,
    );
    expect(stepLbl).toMatch(PSEUDO_RE);
    expect(stepLbl).not.toContain('Clean up audio');

    const prob = targetProblem({ kind: 'long_edge', pixels: 0 }, 'png');
    expect(prob ?? '').toMatch(PSEUDO_RE);

    const time = timeText(null);
    expect(time.title).toMatch(PSEUDO_RE);
    expect(time.title).not.toBe('No time yet');

    const eta = formatEta(95);
    expect(eta).toBeTruthy();

    const dlRun = new DownloadRun();
    dlRun.observe(
      [
        {
          model_id: 'span-4x',
          status: 'downloading',
          progress: 50,
          downloaded_bytes: 50_000_000,
          total_bytes: 100_000_000,
        },
      ],
      1000,
    );
    const dlSummary = dlRun.line(
      1000,
      () => 'SPAN ×4',
      () => 100_000_000,
    );
    expect(dlSummary?.title ?? '').toMatch(PSEUDO_RE);
    expect(dlSummary?.title ?? '').toContain('SPAN ×4');

    const explain = explainPlan(makeAutopilotPlan(), (id) => id);
    expect(explain.length).toBeGreaterThan(0);
    expect(explain[0].label).toMatch(PSEUDO_RE);

    expect(contentDisplayName('photo')).toMatch(PSEUDO_RE);
    expect(contentDisplayName('photo')).not.toBe('Photo');
    const ev = evidenceSentences(makeAutopilotPlan().findings, 1000);
    expect(ev.length).toBeGreaterThan(0);
    expect(ev[0]).toMatch(PSEUDO_RE);

    const prep = preparingNote({ media: makeMedia({ probe_status: 'pending' }) });
    expect(prep).toMatch(PSEUDO_RE);

    expect(
      batchFailureTitle({
        snapshot: {
          runtime: {
            ...base.runtime,
            status_title: '2 of 3 could not be saved',
          },
        },
      }),
    ).toBe(true);
    expect(translateRuntimeTitle('2 of 3 could not be saved')).toMatch(PSEUDO_RE);
    expect(queueSummary({ done: 2, failed: 1, cancelled: 0, skipped: 0, seconds: 12 })).toMatch(
      PSEUDO_RE,
    );
    expect(skippedNote(['too large'], 'photo')).toMatch(PSEUDO_RE);
  });

  it('switches cleanly from pseudo back to exact English strings', async () => {
    const view = render(SaveToField, {
      props: {
        outputDirectory: '/tmp/out',
        chooseOutput: vi.fn(async () => undefined),
        settings: makeSettings(),
        updateSettings: vi.fn(),
      },
    });
    expect(view.container.textContent).toMatch(PSEUDO_RE);

    setLocalePreference('en');
    await tick();
    expect(view.container.textContent).toContain('Save to');
    expect(view.container.textContent).toContain('Next to each original');
    expect(view.container.textContent).toContain('Choose…');
    expect(view.container.textContent).not.toMatch(PSEUDO_RE);
  });
});
