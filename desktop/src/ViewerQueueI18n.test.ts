// @vitest-environment jsdom
import { cleanup, render } from '@testing-library/svelte';
import { tick } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import BackgroundSwitch from './BackgroundSwitch.svelte';
import ComparePane from './ComparePane.svelte';
import EmptyStage from './EmptyStage.svelte';
import FindMarks from './FindMarks.svelte';
import MaskPaint from './MaskPaint.svelte';
import MediaQueue from './MediaQueue.svelte';
import OutputsList from './OutputsList.svelte';
import PaintBar from './PaintBar.svelte';
import PreviewActivity from './PreviewActivity.svelte';
import PreviewPane from './PreviewPane.svelte';
import PreviewPatch from './PreviewPatch.svelte';
import RemoveFill from './RemoveFill.svelte';
import RemoveFind from './RemoveFind.svelte';
import SectionBar from './SectionBar.svelte';
import SplitComparison from './SplitComparison.svelte';
import StepArea from './StepArea.svelte';
import TextFind from './TextFind.svelte';
import VideoComparison from './VideoComparison.svelte';
import VideoTransport from './VideoTransport.svelte';
import ViewerHud from './ViewerHud.svelte';
import {
  detailLines,
  outputGroups,
  pickKindBlock,
  resultDetails,
  sliderBlock,
  slotElapsedTime,
  type CompareItem,
} from './lib/compareOutputs';
import { generativeTooLargeTitle } from './lib/fixRows';
import { countText, triggerText } from './lib/foundMarks';
import { resetLocaleForTests, setLocalePreference, translate } from './lib/i18n';
import { areaTip, brushModes, removeTip, repairTip, targetName, textTip } from './lib/maskPaint';
import { resultActionLabels, trashName } from './lib/outputFormats';
import { runningText, sideMark } from './lib/previewPatch';
import {
  footPreviewTitleFor,
  patchRowLabel,
  sectionDisabledReasonFor,
  squareDisabledReasonFor,
} from './lib/previewSquare';
import { queueModelState } from './lib/queue-timing';
import { describeSide, scaleLabel, sideLabel, skippedFixLines } from './lib/results';
import { chainedUpscaleLabel, interruptedReason, rowRun } from './lib/rowRun';
import { linesText, stampCountsText } from './lib/textLines';
import {
  trashErrorMessage,
  trashMoveAllDialogBody,
  trashMoveAllDialogTitle,
  trashDeleteOneStatus,
  trashMoveAllStatus,
  trashMoveOneStatus,
} from './lib/trashOutputs';
import { sectionLabel } from './lib/videoSection';
import type { JobRecord, MediaItem, MediaResults, PatchState, ResultSummary } from './lib/types';

const PSEUDO_RE = /\[[^\]]+\]/;

function makeMedia(overrides: Partial<MediaItem> = {}): MediaItem {
  return {
    id: 'm1',
    path: '/photos/Lake.jpg',
    name: 'Lake.jpg',
    kind: 'image',
    width: 1600,
    height: 1067,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: 'data:image/png;base64,AAAA',
    probe_status: 'ready',
    error: '',
    selected: true,
    ...overrides,
  };
}

function makeResult(id: string, overrides: Partial<ResultSummary> = {}): ResultSummary {
  return {
    job_id: id,
    completed_at: Date.UTC(2026, 0, 2),
    status: 'completed',
    kind: 'upscale',
    output_path: `/out/${id}.png`,
    output_name: `${id}.png`,
    available: true,
    model_id: id,
    model_label: 'SPAN ×4',
    scale: 4,
    prompt: '',
    max_dimension: 0,
    stages: [{ kind: 'upscale', model_id: 'span', model_label: 'SPAN ×4' }],
    notes: '',
    elapsed_seconds: 31,
    ui: { quality: 'quick', content: 'photo', recipe_name: '', fixes: ['noise', 'faces'] },
    ...overrides,
  };
}

function makeJob(id: string, overrides: Partial<JobRecord> = {}): JobRecord {
  return {
    id,
    media_id: 'm1',
    media_name: 'Lake.jpg',
    media_kind: 'image',
    status: 'queued',
    progress: 0,
    output_path: '',
    error: '',
    created_at: 1000,
    model_label: 'SPAN ×4',
    ...overrides,
  };
}

function makeCompareItem(id: string, overrides: Partial<CompareItem> = {}): CompareItem {
  return {
    key: id,
    pick: { kind: 'output', media_id: 'm1', job_id: id },
    media_name: 'Lake.jpg',
    label: 'SPAN ×4',
    meta: '4×',
    preview_data_url: 'data:image/png;base64,AAAA',
    width: 1600,
    height: 1067,
    status: 'ready',
    error: '',
    ...overrides,
  };
}

describe('Lane D i18n extraction (Viewer, Compare, Painting, Find, and Media Queue)', () => {
  beforeEach(() => {
    resetLocaleForTests();
    window.localStorage.setItem('localsr.i18n.pseudo', '1');
    setLocalePreference('pseudo');
  });

  afterEach(() => {
    cleanup();
    window.localStorage.removeItem('localsr.i18n.pseudo');
    resetLocaleForTests();
  });

  it('localizes Lane D lib helpers under pseudo-locale and keeps non-English detailLines/slotElapsedTime working', () => {
    const res = makeResult('r1', { notes: 'no faces were found' });
    const details = resultDetails(res, 6400, 4268);
    expect(details.length).toBeGreaterThanOrEqual(5);
    for (const fact of details) {
      expect(fact).toMatch(PSEUDO_RE);
    }
    expect(details[0]).toContain('SPAN ×4');
    // detailLines and slotElapsedTime must keep working on localized facts.
    const packed = detailLines(details, 4);
    expect(packed[0]).toEqual([details[0]]);
    expect(packed[1]).toEqual([details[1]]);
    expect(slotElapsedTime({ details })).toContain(`31 ${translate('estimate.time.unitSecond')}`);

    expect(
      pickKindBlock([{ kind: 'original', media_id: 'v1' }], { kind: 'original', media_id: 'i1' }, [
        { id: 'v1', kind: 'video' },
        { id: 'i1', kind: 'image' },
      ]),
    ).toMatch(PSEUDO_RE);
    expect(sliderBlock([{ kind: 'original', media_id: 'm1' }])).toMatch(PSEUDO_RE);
    expect(
      sliderBlock([
        { kind: 'original', media_id: 'm1' },
        { kind: 'original', media_id: 'm2' },
      ]),
    ).toMatch(PSEUDO_RE);

    expect(targetName({ kind: 'repair' })).toMatch(PSEUDO_RE);
    expect(targetName({ kind: 'area', step: 'noise', label: 'Noise' })).toMatch(PSEUDO_RE);
    expect(brushModes({ kind: 'repair' })[0].label).toMatch(PSEUDO_RE);
    expect(brushModes({ kind: 'text' }, true)[1].title).toMatch(PSEUDO_RE);
    expect(repairTip(true, '30 MB')).toMatch(PSEUDO_RE);
    expect(repairTip(true, '30 MB')).toContain('MI-GAN');
    expect(removeTip('30 MB', 0.15)).toMatch(PSEUDO_RE);
    expect(areaTip('Noise')).toMatch(PSEUDO_RE);
    expect(textTip(true, true)).toMatch(PSEUDO_RE);

    expect(triggerText(0, false)).toMatch(PSEUDO_RE);
    expect(triggerText(3, false)).toMatch(PSEUDO_RE);
    expect(countText(2, 1)).toMatch(PSEUDO_RE);
    expect(linesText(0)).toMatch(PSEUDO_RE);
    expect(linesText(4)).toMatch(PSEUDO_RE);
    expect(stampCountsText([{ kind: 'date' }, { kind: 'text' }])).toMatch(PSEUDO_RE);
    expect(generativeTooLargeTitle({ share: 0.25, limit: 0.15 })).toMatch(PSEUDO_RE);

    expect(sectionLabel({ start: 2, end: 7 })).toMatch(PSEUDO_RE);
    expect(runningText({ done: 1, total: 4 }, 'Noise', 3)).toMatch(PSEUDO_RE);
    expect(sideMark({ state: 'stale', steps: [] } as unknown as PatchState, false)).toMatch(
      PSEUDO_RE,
    );
    expect(patchRowLabel('upscale')).toMatch(PSEUDO_RE);
    expect(
      squareDisabledReasonFor({
        patchJobBusy: true,
        previewMediaReason: '',
        patchSequence: false,
        patchPlan: [],
        suggestionPick: null,
      }),
    ).toMatch(PSEUDO_RE);
    expect(
      sectionDisabledReasonFor({
        otherJobBusy: false,
        previewMediaReason: '',
        sectionSequence: false,
        previewVideoWaiting: false,
        previewVideoReady: false,
        hasNothingToRun: false,
      }),
    ).toMatch(PSEUDO_RE);
    expect(
      footPreviewTitleFor({
        anyPreviewOn: true,
        patchOn: true,
        sectionOn: false,
        sectionState: { kind: 'ready', seconds: null },
        bothPreviewsOffered: false,
        patchJobBusy: false,
        otherJobBusy: false,
        previewMediaReason: '',
        squareOffered: true,
        squareDisabled: false,
        patchSequence: false,
        selectedMediaKind: 'image',
        sectionOffer: false,
        sectionDisabled: false,
        sectionDisabledReason: '',
      }),
    ).toMatch(PSEUDO_RE);

    expect(scaleLabel(res, { width: 6400, height: 4268 }, { width: 1600, height: 1067 })).toMatch(
      PSEUDO_RE,
    );
    expect(sideLabel(undefined)).toMatch(PSEUDO_RE);
    expect(describeSide('original', undefined, undefined, makeMedia()).label).toMatch(PSEUDO_RE);
    expect(
      skippedFixLines({ skipped: [{ step: 'Faces', reason: 'no faces found' }], ui: null })[0],
    ).toMatch(PSEUDO_RE);

    const jobs = [
      makeJob('j1', { status: 'running', progress: 42 }),
      makeJob('j2', { status: 'queued', created_at: 2000 }),
    ];
    expect(rowRun(jobs, 'm1', 'j1').text).toMatch(PSEUDO_RE);
    expect(rowRun(jobs, 'm1', 'j1').lines[1].text).toMatch(PSEUDO_RE);
    expect(chainedUpscaleLabel(makeJob('j3', { label: 'Upscale 2×' }))).toMatch(PSEUDO_RE);
    expect(interruptedReason(undefined)).toMatch(PSEUDO_RE);
    expect(queueModelState(jobs, 'm1', 'j1')).toMatch(PSEUDO_RE);

    expect(trashName('macos')).toMatch(PSEUDO_RE);
    expect(resultActionLabels('/out/a.png', 'Finder').reveal).toMatch(PSEUDO_RE);
    expect(trashErrorMessage({ name: 'a.png', kind: 'in_use' }, 'Trash')).toMatch(PSEUDO_RE);
    expect(trashMoveOneStatus('a.png', 'Trash')).toMatch(PSEUDO_RE);
    expect(trashDeleteOneStatus('a.png')).toMatch(PSEUDO_RE);
    expect(trashMoveAllStatus(2, 0, 'Trash')).toMatch(PSEUDO_RE);
    expect(trashMoveAllStatus(0, 0, 'Recycle Bin', undefined, 2)).toMatch(PSEUDO_RE);
    expect(trashMoveAllStatus(1, 0, 'Recycle Bin', undefined, 1)).toMatch(PSEUDO_RE);
    expect(trashMoveAllStatus(1, 1, 'Recycle Bin', undefined, 1)).toMatch(PSEUDO_RE);
    expect(trashMoveAllDialogTitle(2, 'Trash')).toMatch(PSEUDO_RE);
    expect(trashMoveAllDialogBody('Trash')).toMatch(PSEUDO_RE);
  });

  it('renders viewer, transport, section, HUD, and empty-stage components in pseudo-locale', () => {
    const empty = render(EmptyStage, { addFiles: vi.fn(), addFolder: vi.fn() });
    expect(empty.container.textContent).toMatch(PSEUDO_RE);
    expect(empty.container.textContent).not.toContain('Drop photos or videos here');
    expect(empty.container.textContent).not.toContain('Start from a workflow…');
    empty.unmount();

    const hud = render(ViewerHud, {
      placement: 'bar',
      zoom: 1,
      minZoom: 1,
      maxZoom: 8,
      actualPixelZoom: 2,
      onZoomOut: vi.fn(),
      onZoomIn: vi.fn(),
      onFit: vi.fn(),
      onActualSize: vi.fn(),
    });
    expect(hud.container.textContent).toMatch(PSEUDO_RE);
    expect(hud.container.textContent).not.toContain('Fit');
    expect(hud.container.querySelector('[aria-label]')?.getAttribute('aria-label')).toMatch(
      PSEUDO_RE,
    );
    hud.unmount();

    const bg = render(BackgroundSwitch, { value: 'checker', set: vi.fn() });
    expect(bg.container.querySelector('button')?.getAttribute('aria-label')).toMatch(PSEUDO_RE);
    bg.unmount();

    const transport = render(VideoTransport, {
      playing: false,
      currentTime: 1,
      duration: 5,
      playbackRate: 1,
      toggle: vi.fn(),
      seek: vi.fn(),
      nextRate: vi.fn(),
      step: vi.fn(),
      frames: 120,
      frame: 24,
      sequence: true,
      section: { start: 1, end: 4 },
      onSectionSet: vi.fn(),
    });
    expect(
      transport.container.querySelector('.video-transport')?.getAttribute('aria-label'),
    ).toMatch(PSEUDO_RE);
    expect(transport.container.querySelector('.transport-frame')?.textContent).toMatch(PSEUDO_RE);
    transport.unmount();

    const section = render(SectionBar, {
      range: { start: 0, end: 5 },
      phase: { kind: 'done', stale: true, seconds: 10 },
    });
    expect(section.container.textContent).toMatch(PSEUDO_RE);
    expect(section.container.textContent).not.toContain('Out of date');
    expect(section.container.textContent).not.toContain('Showing');
    section.unmount();

    const activity = render(PreviewActivity, {
      media: makeMedia({ probe_status: 'pending', probe_stage: 'decoding_image' }),
    });
    expect(activity.container.textContent).toMatch(PSEUDO_RE);
    expect(activity.container.textContent).not.toContain('Preparing preview…');
    expect(activity.container.textContent).not.toContain('Reading image pixels');
    activity.unmount();

    const split = render(SplitComparison, {
      stageStyle: '',
      split: true,
      view: 'split',
      peeking: false,
      resultClip: 50,
      showing: { src: '', label: 'SPAN ×4', state: 'loading', error: '' },
      divider: { x: 100, top: 0, bottom: 200, handleY: 100, percent: 50 },
      dividerDown: vi.fn(),
      dividerMove: vi.fn(),
      dividerUp: vi.fn(),
      dividerKey: vi.fn(),
    });
    expect(split.container.textContent).toMatch(PSEUDO_RE);
    expect(split.container.textContent).not.toContain('Loading SPAN ×4…');
    split.unmount();

    const videoComp = render(VideoComparison, {
      originalSrc: 'https://fixture/orig.mp4',
      enhancedSrc: 'https://fixture/enh.mp4',
    });
    expect(videoComp.container.querySelector('.video-loading')?.textContent).toMatch(PSEUDO_RE);
    expect(videoComp.container.textContent).not.toContain('Loading video comparison…');
    videoComp.unmount();
  });

  it('renders paint, mask, find bars, and step area in pseudo-locale', () => {
    const bar = render(PaintBar, {
      mode: 'paint',
      size: 12,
      limits: { min: 2, max: 64 },
      canUndo: true,
      canClear: true,
      onMode: vi.fn(),
      onSize: vi.fn(),
      onUndo: vi.fn(),
      onClear: vi.fn(),
      onDone: vi.fn(),
      onInvert: vi.fn(),
      onPreview: vi.fn(),
      name: '[Ðüšţ & šçŕåţçĥëš]',
      tip: '[Ţïþ]',
    });
    expect(bar.container.textContent).toMatch(PSEUDO_RE);
    expect(bar.container.textContent).not.toContain('Undo');
    expect(bar.container.textContent).not.toContain('Invert');
    expect(bar.container.textContent).not.toContain('Done');
    bar.unmount();

    const mask = render(MaskPaint, {
      media: { width: 100, height: 100 },
      stageStyle: '',
      stage: { width: 100, height: 100 },
      foundRegions: [{ kind: 'date', corners: [0, 0, 10, 0, 10, 10, 0, 10] }],
    });
    expect(
      mask.container.querySelector('.found-regions-layer')?.getAttribute('aria-label'),
    ).toMatch(PSEUDO_RE);
    expect(
      mask.container.querySelector('.found-region-outline')?.getAttribute('aria-label'),
    ).toMatch(PSEUDO_RE);
    mask.unmount();

    const find = render(FindMarks, {
      found: 3,
      painted: 1,
      many: true,
      searched: true,
      sensitivity: 0.35,
      setSensitivity: vi.fn(),
      find: vi.fn(),
      stop: vi.fn(),
      clearFound: vi.fn(),
      open: true,
    });
    expect(find.container.textContent).toMatch(PSEUDO_RE);
    expect(find.container.textContent).not.toContain('Find again');
    expect(find.container.textContent).not.toContain('Many marks.');
    find.unmount();

    const rFind = render(RemoveFind, {
      status: 'found',
      regions: [{ kind: 'date', corners: [0, 0, 10, 0, 10, 10, 0, 10] }],
      find: vi.fn(),
      stop: vi.fn(),
      paintOver: vi.fn(),
      clearFound: vi.fn(),
      open: true,
    });
    expect(rFind.container.textContent).toMatch(PSEUDO_RE);
    expect(rFind.container.textContent).not.toContain('Date stamp');
    expect(rFind.container.textContent).not.toContain('Paint over these');
    rFind.unmount();

    const rFill = render(RemoveFill, {
      method: 'auto',
      blocked: () => '',
      generativeTooLarge: { share: 0.25, limit: 0.15 },
      choose: vi.fn(),
    });
    expect(rFill.container.querySelector('select')?.getAttribute('aria-label')).toMatch(PSEUDO_RE);
    expect(rFill.container.textContent).toContain('MI-GAN');
    expect(rFill.container.textContent).not.toContain('area too large');
    rFill.unmount();

    const tFind = render(TextFind, {
      status: 'found',
      count: 4,
      open: true,
    });
    expect(tFind.container.textContent).toMatch(PSEUDO_RE);
    expect(tFind.container.textContent).not.toContain('Find text');
    tFind.unmount();

    const area = render(StepArea, {
      painted: true,
      inverted: true,
      paint: vi.fn(),
      whole: vi.fn(),
    });
    expect(area.container.textContent).toMatch(PSEUDO_RE);
    expect(area.container.textContent).not.toContain('Everything but the paint');
    expect(area.container.textContent).not.toContain('Whole photo');
    area.unmount();
  });

  it('renders PreviewPatch, PreviewPane, ComparePane, OutputsList, and MediaQueue in pseudo-locale and switches live', async () => {
    const patch = render(PreviewPatch, {
      media: { id: 'm1', width: 1024, height: 1024 },
      stageStyle: '',
      zoom: 1,
      canvas: { width: 800, height: 600 },
      stage: { width: 512, height: 512 },
      pan: { x: 0, y: 0 },
      region: { x: 256, y: 256, width: 256, height: 256 },
      showFrame: true,
      loadingPhoto: false,
      patch: {
        media_id: 'm1',
        state: 'stale',
        region: { x: 256, y: 256, width: 256, height: 256 },
        estimate_seconds: 12,
        error: '',
        steps: [],
      },
      plan: [{ key: 'upscale', name: '4×' }],
    });
    expect(patch.container.textContent).toMatch(PSEUDO_RE);
    expect(patch.container.textContent).not.toContain('Move');
    expect(patch.container.textContent).not.toContain('Update preview');
    patch.unmount();

    const preview = render(PreviewPane, {
      selectedMedia: makeMedia(),
      resultPreview: 'data:image/png;base64,BBBB',
      completedVideoOutput: '',
      showingLabel: 'SPAN ×4',
      patchAvailable: true,
      patchPlan: [{ key: 'upscale', name: '4×' }],
    });
    expect(preview.container.textContent).toMatch(PSEUDO_RE);
    expect(preview.container.textContent).not.toContain('Preview on photo');
    expect(preview.container.textContent).not.toContain('Split');
    preview.unmount();

    const compare = render(ComparePane, {
      items: [makeCompareItem('one'), makeCompareItem('two')],
      layout: 'slider',
      setLayout: vi.fn(),
      swapItems: vi.fn(),
      removeItem: vi.fn(),
      close: vi.fn(),
      asTab: false,
    });
    expect(compare.container.textContent).toMatch(PSEUDO_RE);
    expect(compare.container.textContent).not.toContain('Slider');
    expect(compare.container.textContent).not.toContain('Boxes');
    expect(compare.container.textContent).not.toContain('Details');
    compare.unmount();

    const media = makeMedia();
    const groups = outputGroups(
      [media],
      [{ media_id: 'm1', results: [makeResult('r1')] } as MediaResults],
    );
    const outputs = render(OutputsList, {
      groups,
      picks: [{ kind: 'original', media_id: 'm1' }],
      togglePick: vi.fn(),
      clearPicks: vi.fn(),
      clearOutputs: vi.fn(),
      openCompare: vi.fn(),
      compareActive: false,
      showResult: vi.fn(),
    });
    expect(outputs.container.textContent).toMatch(PSEUDO_RE);
    expect(outputs.container.textContent).not.toContain('Unpick all');
    expect(outputs.container.textContent).not.toContain('1 output');

    // Live switch back to English updates DOM immediately and preserves exact wording.
    setLocalePreference('en');
    await tick();
    expect(outputs.container.textContent).toContain('Unpick all');
    expect(outputs.container.textContent).toContain('1 output');
    outputs.unmount();

    setLocalePreference('pseudo');
    const queue = render(MediaQueue, {
      groups: [],
      picks: [],
      togglePick: vi.fn(),
      clearPicks: vi.fn(),
      clearOutputs: vi.fn(),
      showResult: vi.fn(),
      openCompare: vi.fn(),
      compareActive: false,
      items: [
        makeMedia({ id: 'm1', name: 'a.jpg', selected: true }),
        makeMedia({ id: 'm2', name: 'b.jpg', selected: false, probe_status: 'failed' }),
      ],
      jobs: [makeJob('j1', { media_id: 'm1', status: 'running', progress: 50 })],
      activeJobId: 'j1',
      scopeWarning: false,
      scopeHint: '',
      benchmarkRunning: false,
      inflightMediaIds: new Set(['m1']),
      addFiles: async () => undefined,
      selectQueueMedia: async () => undefined,
      addFolder: async () => undefined,
      removeMedia: async () => undefined,
      clearMedia: vi.fn(),
    });
    expect(queue.container.textContent).toMatch(PSEUDO_RE);
    expect(queue.container.textContent).not.toContain("Can't open");
    expect(queue.container.textContent).not.toContain('Running');
    queue.unmount();
  });
});
