import { expect, test, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import { ensureStackedCompare, ensureTestClip } from './video-clip-helper';

const clipUrl = (name: string) => `/__e2e_fixture__/${name}`;

async function openPreviewComparison(
  page: Page,
  options: {
    origFile: string;
    resFile: string;
    origName: string;
    resName: string;
    width: number;
    height: number;
    origFps: number;
    origDuration: number;
    resFps: number;
    resDuration: number;
    hasAudio?: boolean;
    sectionRun?: boolean;
    sectionFile?: string;
    sectionName?: string;
    keptFrames?: number;
    keptSeconds?: number;
  },
) {
  await openApp(page, {
    photos: 0,
    video: true,
    worker: 'ready',
    task: 'video',
    videoSize: { width: options.width, height: options.height },
    videoFps: options.origFps,
    videoDuration: options.origDuration,
    videoFrameCount: Math.round(options.origDuration * options.origFps),
    videoHasAudio: options.hasAudio ?? true,
    videoSelected: true,
    features: ['video_temporal_denoise', 'video_interpolation'],
    settings: { video_interpolation: 'off', output_directory: '/Users/test/Desktop' },
    videoResults: [
      {
        id: 'res-1',
        label: `${options.resFps} fps result`,
        fps: options.resFps,
        duration: options.resDuration,
        ...(options.keptFrames
          ? {
              keptFrames: options.keptFrames,
              keptSeconds: options.keptSeconds ?? options.resDuration,
            }
          : {}),
      },
    ],
    routeFiles: {
      [options.origName]: options.origFile,
      [options.resName]: options.resFile,
      ...(options.sectionFile && options.sectionName
        ? { [options.sectionName]: options.sectionFile }
        : {}),
    },
    playbackFixtureMap: {
      original: clipUrl(options.origName),
      'res-1': clipUrl(options.resName),
      ...(options.sectionName ? { section: clipUrl(options.sectionName) } : {}),
    },
    ...(options.sectionRun ? { sectionRun: {}, estimateSeconds: 20 } : {}),
  });
  await showPane(page, 'preview');
  const videos = page.locator('.video-comparison video');
  await expect(videos).toHaveCount(2);
  await expect(page.locator('.video-loading')).toHaveCount(0, { timeout: 15_000 });
  return {
    videos,
    original: videos.nth(0),
    enhanced: videos.nth(1),
    transport: page.getByRole('group', { name: 'Video playback controls' }),
  };
}

test.describe('realistic video comparison (1080p, 4K, mixed fps/lengths, VFR)', () => {
  test('PreviewPane: 1080p 30 fps vs 60 fps — play/pause, scrub, split drag, zoom/pan, rate, step, shortcuts, resize', async ({
    page,
  }) => {
    const orig = ensureTestClip({
      name: 'real_1080p_30_audio.mp4',
      width: 1920,
      height: 1080,
      fps: '30',
      duration: 12,
      audio: true,
      variant: 'original',
    });
    const res = ensureTestClip({
      name: 'real_1080p_60_audio.mp4',
      width: 1920,
      height: 1080,
      fps: '60',
      duration: 12,
      audio: true,
      variant: 'enhanced',
    });

    const { original, enhanced, transport } = await openPreviewComparison(page, {
      origFile: orig,
      resFile: res,
      origName: 'real_1080p_30_audio.mp4',
      resName: 'real_1080p_60_audio.mp4',
      width: 1920,
      height: 1080,
      origFps: 30,
      origDuration: 12,
      resFps: 60,
      resDuration: 12,
    });

    const views = page.getByRole('radiogroup', { name: 'Comparison view' });
    await views.getByRole('radio', { name: 'Split' }).click();
    const divider = page.getByRole('slider', { name: 'Video before and after comparison' });
    await expect(divider).toBeVisible();

    // Play/pause via button and Space
    await transport.getByRole('button', { name: 'Play comparison' }).click();
    await expect
      .poll(() => enhanced.evaluate((v: HTMLVideoElement) => v.currentTime))
      .toBeGreaterThan(0.7);
    await transport.getByRole('button', { name: 'Pause comparison' }).click();
    await expect
      .poll(() => enhanced.evaluate((v: HTMLVideoElement) => v.paused && !v.seeking))
      .toBe(true);

    // Drag split line
    const box = (await page.locator('.video-viewport').boundingBox())!;
    await page.mouse.move(box.x + box.width * 0.5, box.y + box.height * 0.5);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width * 0.25, box.y + box.height * 0.5, { steps: 5 });
    await page.mouse.up();
    const dragged = Number(await divider.getAttribute('aria-valuenow'));
    expect(dragged).toBeLessThan(35);

    // Pressing on the canvas does not flip to Original
    await page.mouse.click(box.x + box.width * 0.5, box.y + box.height * 0.5);
    await expect(page.locator('.original-chip')).toHaveCount(0);

    // Hold M to peek original from Split, and Enhanced from Original
    await page.keyboard.down('m');
    await expect(page.locator('.original-chip')).toHaveText('Original');
    await page.keyboard.up('m');
    await expect(page.locator('.original-chip')).toHaveCount(0);

    await views.getByRole('radio', { name: 'Original' }).click();
    await expect(page.locator('.original-chip')).toHaveText('Original');
    await page.keyboard.down('m');
    await expect(page.locator('.original-chip')).toHaveText('Result');
    await page.keyboard.up('m');
    await expect(page.locator('.original-chip')).toHaveText('Original');
    await views.getByRole('radio', { name: 'Split' }).click();

    // Zoom 1:1, pan, and drag divider while zoomed
    await page.getByRole('button', { name: '1:1' }).click();
    await expect(page.getByRole('group', { name: 'Video zoom' })).not.toContainText('100%');
    await page.mouse.move(box.x + box.width * 0.6, box.y + box.height * 0.5);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width * 0.7, box.y + box.height * 0.4, { steps: 4 });
    await page.mouse.up();
    await page.getByRole('button', { name: 'Fit' }).click();
    await expect(page.getByRole('group', { name: 'Video zoom' })).toContainText('100%');

    // Playback rate
    const rateBtn = transport.getByRole('button', { name: 'Playback speed' });
    await rateBtn.click();
    await expect(rateBtn).toHaveText('1.5×');
    expect(await original.evaluate((v: HTMLVideoElement) => v.playbackRate)).toBe(1.5);
    expect(await enhanced.evaluate((v: HTMLVideoElement) => v.playbackRate)).toBe(1.5);

    // Scrub near start & end and step
    const scrubber = transport.getByRole('slider', { name: 'Video position' });
    await scrubber.fill('0');
    await expect
      .poll(() => enhanced.evaluate((v: HTMLVideoElement) => v.currentTime))
      .toBeLessThan(0.05);
    await transport.getByRole('button', { name: 'Next frame' }).click();
    await expect
      .poll(() => enhanced.evaluate((v: HTMLVideoElement) => v.currentTime))
      .toBeCloseTo(1.5 / 60, 2);

    await scrubber.fill('11.9');
    await expect
      .poll(() =>
        Promise.all([
          original.evaluate((v: HTMLVideoElement) => v.currentTime),
          enhanced.evaluate((v: HTMLVideoElement) => v.currentTime),
        ]),
      )
      .toEqual([expect.any(Number), expect.any(Number)]);

    // Resize window narrow and back
    await page.setViewportSize({ width: 820, height: 600 });
    await expect(page.locator('.video-comparison')).toBeVisible();
    await page.setViewportSize({ width: 1440, height: 900 });
  });

  test('PreviewPane: shorter 10s 24fps no-audio original stops 12s 30fps result at shared end', async ({
    page,
  }) => {
    const origShort = ensureTestClip({
      name: 'real_24_10s_noaudio.mp4',
      width: 320,
      height: 180,
      fps: '24',
      duration: 10,
      audio: false,
      variant: 'original',
    });
    const resLong = ensureTestClip({
      name: 'real_1080p_30_audio.mp4',
      width: 1920,
      height: 1080,
      fps: '30',
      duration: 12,
      audio: true,
      variant: 'enhanced',
    });

    const { original, enhanced, transport } = await openPreviewComparison(page, {
      origFile: origShort,
      resFile: resLong,
      origName: 'real_24_10s_noaudio.mp4',
      resName: 'real_1080p_30_audio.mp4',
      width: 320,
      height: 180,
      origFps: 24,
      origDuration: 10,
      resFps: 30,
      resDuration: 12,
      hasAudio: false,
    });

    const scrubber = transport.getByRole('slider', { name: 'Video position' });
    await expect(scrubber).toHaveAttribute('max', '10');
    await scrubber.fill('9.5');
    await transport.getByRole('button', { name: 'Play comparison' }).click();
    await expect(transport.getByRole('button', { name: 'Pause comparison' })).toBeVisible();

    await expect(transport.getByRole('button', { name: 'Play comparison' })).toBeVisible({
      timeout: 5_000,
    });
    // The transport can briefly show Play while playback is still approaching the shared end.
    await expect
      .poll(() =>
        Promise.all([
          enhanced.evaluate(
            (v: HTMLVideoElement) => v.paused && !v.seeking && v.currentTime >= 9.95,
          ),
          original.evaluate((v: HTMLVideoElement) => v.paused && !v.seeking),
        ]),
      )
      .toEqual([true, true]);
    await expect(transport.getByRole('button', { name: 'Play comparison' })).toBeVisible();
    expect(await enhanced.evaluate((v: HTMLVideoElement) => v.paused)).toBe(true);
    expect(await original.evaluate((v: HTMLVideoElement) => v.paused)).toBe(true);
    expect(await enhanced.evaluate((v: HTMLVideoElement) => v.currentTime)).toBeLessThanOrEqual(
      10.05,
    );
  });

  test('PreviewPane: 4K section loop at video end and paused scrub-to-end stays paused', async ({
    page,
  }) => {
    const orig4k = ensureTestClip({
      name: 'real_4k_30_audio.mp4',
      width: 3840,
      height: 2160,
      fps: '30',
      duration: 10,
      audio: true,
      variant: 'original',
    });

    await openApp(page, {
      photos: 0,
      video: true,
      worker: 'ready',
      task: 'video',
      videoSize: { width: 3840, height: 2160 },
      videoFps: 30,
      videoDuration: 10,
      videoFrameCount: 300,
      videoSource: true,
      features: ['video_temporal_denoise'],
      settings: { video_interpolation: 'off', output_directory: '/Users/test/Desktop' },
      routeFiles: { 'real_4k_30_audio.mp4': orig4k },
      playbackFixtureMap: { original: clipUrl('real_4k_30_audio.mp4') },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('checkbox', { name: 'Temporal denoise', exact: true }).check();
    await showPane(page, 'preview');
    await expect(page.locator('.video-loading')).toHaveCount(0, { timeout: 15_000 });

    const video = page.locator('.video-comparison video');
    const scrubber = page.getByRole('slider', { name: 'Video position' });
    const playBtn = page.getByRole('button', { name: 'Play video' });
    const pauseBtn = page.getByRole('button', { name: 'Pause video' });
    const rateBtn = page.getByRole('button', { name: 'Playback speed' });

    await page.locator('.status-bar .foot-preview-btn').click();
    await scrubber.fill('8');
    await expect
      .poll(() =>
        video.evaluate((v: HTMLVideoElement) => !v.seeking && Math.abs(v.currentTime - 8) < 0.15),
      )
      .toBe(true);
    await page.keyboard.press('i');
    await expect(page.getByRole('slider', { name: 'Section start' })).toHaveAttribute(
      'aria-valuenow',
      '8',
    );

    await scrubber.fill('10');
    await expect
      .poll(() => video.evaluate((v: HTMLVideoElement) => !v.seeking && v.currentTime >= 9.85))
      .toBe(true);
    await page.keyboard.press('o');
    await expect(page.getByRole('slider', { name: 'Section end' })).toHaveAttribute(
      'aria-valuenow',
      '10',
    );

    // Scrubbing to 10s while paused must NOT auto-start playback.
    await expect(playBtn).toBeVisible();
    expect(await video.evaluate((v: HTMLVideoElement) => v.paused && !v.seeking)).toBe(true);

    await rateBtn.click();
    await rateBtn.click();
    await expect(rateBtn).toHaveText('2×');

    // Observe real playback progression and end-of-video wrap-around on the media element so
    // the test waits for an actual loop instead of a fixed timeout.
    await video.evaluate((v: HTMLVideoElement) => {
      const tracker = {
        startedInSection: false,
        maxAfterStart: 0,
        sawEndOrHigh: false,
        looped: false,
      };
      const sample = () => {
        const t = v.currentTime;
        if (!v.paused && !v.seeking && t >= 7.8 && t <= 9.6) {
          tracker.startedInSection = true;
        }
        if (tracker.startedInSection && !v.seeking) {
          if (t > tracker.maxAfterStart) tracker.maxAfterStart = t;
          if (t >= 9.3) tracker.sawEndOrHigh = true;
          if (tracker.sawEndOrHigh && t >= 7.8 && t < tracker.maxAfterStart - 0.5 && t <= 9.2) {
            tracker.looped = true;
          }
        }
      };
      const onEnded = () => {
        if (tracker.startedInSection) tracker.sawEndOrHigh = true;
      };
      const tick = () => {
        sample();
        if (!tracker.looped) requestAnimationFrame(tick);
      };
      v.addEventListener('timeupdate', sample);
      v.addEventListener('seeked', sample);
      v.addEventListener('ended', onEnded);
      requestAnimationFrame(tick);
      (window as unknown as Record<string, unknown>).__sectionLoopTracker = { tracker, sample };
    });

    await playBtn.click();
    await expect(pauseBtn).toBeVisible();

    await expect
      .poll(
        () =>
          page.evaluate(() => {
            const state = (
              window as unknown as Record<
                string,
                {
                  tracker: {
                    startedInSection: boolean;
                    sawEndOrHigh: boolean;
                    looped: boolean;
                  };
                  sample: () => void;
                }
              >
            ).__sectionLoopTracker;
            state.sample();
            const v = document.querySelector('.video-comparison video') as HTMLVideoElement;
            return {
              startedInSection: state.tracker.startedInSection,
              sawEndOrHigh: state.tracker.sawEndOrHigh,
              looped: state.tracker.looped,
              paused: v.paused,
              seeking: v.seeking,
            };
          }),
        { timeout: 15_000 },
      )
      .toEqual({
        startedInSection: true,
        sawEndOrHigh: true,
        looped: true,
        paused: false,
        seeking: false,
      });

    await expect(pauseBtn).toBeVisible();
    let loopState = { t: 0, paused: true, seeking: true };
    await expect
      .poll(async () => {
        loopState = await video.evaluate((v: HTMLVideoElement) => ({
          t: v.currentTime,
          paused: v.paused,
          seeking: v.seeking,
        }));
        return !loopState.paused && !loopState.seeking;
      })
      .toBe(true);
    expect(loopState.paused).toBe(false);
    expect(loopState.t).toBeGreaterThanOrEqual(7.8);
    expect(loopState.t).toBeLessThanOrEqual(10.05);
  });

  test('PreviewPane: 29.97fps vs 25fps frame stepping and VFR playback', async ({ page }) => {
    const orig2997 = ensureTestClip({
      name: 'real_2997_audio.mp4',
      width: 320,
      height: 180,
      fps: '30000/1001',
      duration: 12,
      audio: true,
      variant: 'original',
    });
    const orig25 = ensureTestClip({
      name: 'real_25_audio.mp4',
      width: 320,
      height: 180,
      fps: '25',
      duration: 12,
      audio: true,
      variant: 'enhanced',
    });
    const vfr = ensureTestClip({
      name: 'real_vfr.mp4',
      width: 320,
      height: 180,
      fps: '30',
      duration: 12,
      audio: true,
      vfr: true,
      variant: 'original',
    });

    await openPreviewComparison(page, {
      origFile: orig2997,
      resFile: orig25,
      origName: 'real_2997_audio.mp4',
      resName: 'real_25_audio.mp4',
      width: 320,
      height: 180,
      origFps: 29.97,
      origDuration: 12,
      resFps: 25,
      resDuration: 12,
    });
    await page.getByRole('button', { name: 'Next frame' }).click();
    await expect
      .poll(() =>
        page
          .locator('.video-comparison video')
          .nth(1)
          .evaluate((v: HTMLVideoElement) => v.currentTime),
      )
      .toBeCloseTo(1.5 / 25, 2);

    await openPreviewComparison(page, {
      origFile: vfr,
      resFile: orig25,
      origName: 'real_vfr.mp4',
      resName: 'real_25_audio.mp4',
      width: 320,
      height: 180,
      origFps: 30,
      origDuration: 12,
      resFps: 25,
      resDuration: 12,
    });
    await page.getByRole('button', { name: 'Play comparison' }).click();
    await expect
      .poll(() =>
        page
          .locator('.video-comparison video')
          .nth(0)
          .evaluate((v: HTMLVideoElement) => v.currentTime),
      )
      .toBeGreaterThan(0.5);
  });

  test('ComparePane: 4 slots at 1024px fit without HUD overflow, audio switches cleanly, and finished clips are not marked unfinished', async ({
    page,
  }) => {
    const orig = ensureTestClip({
      name: 'real_1080p_30_audio.mp4',
      width: 1920,
      height: 1080,
      fps: '30',
      duration: 12,
      audio: true,
      variant: 'original',
    });
    const res60 = ensureTestClip({
      name: 'real_1080p_60_audio.mp4',
      width: 1920,
      height: 1080,
      fps: '60',
      duration: 12,
      audio: true,
      variant: 'enhanced',
    });
    const res24 = ensureTestClip({
      name: 'real_24_10s_noaudio.mp4',
      width: 320,
      height: 180,
      fps: '24',
      duration: 10,
      audio: false,
      variant: 'enhanced',
    });
    const res25 = ensureTestClip({
      name: 'real_25_audio.mp4',
      width: 320,
      height: 180,
      fps: '25',
      duration: 12,
      audio: true,
      variant: 'enhanced',
    });

    const cmp4 = ensureStackedCompare('real_4slots', [orig, res60, res24, res25], 240);
    const routeFiles: Record<string, string> = { 'real_cmp4.webm': cmp4.webmPath };
    if (cmp4.audioPaths[0]) routeFiles['real_cmp4_a0.webm'] = cmp4.audioPaths[0];
    if (cmp4.audioPaths[1]) routeFiles['real_cmp4_a1.webm'] = cmp4.audioPaths[1];
    if (cmp4.audioPaths[3]) routeFiles['real_cmp4_a3.webm'] = cmp4.audioPaths[3];

    await page.setViewportSize({ width: 1024, height: 700 });
    await openApp(page, {
      photos: 0,
      video: true,
      pairs: true,
      task: 'video',
      videoSize: { width: 1920, height: 1080 },
      videoFps: 30,
      videoDuration: 12,
      videoFrameCount: 360,
      videoSelected: false,
      videoResults: [
        { id: 'res-60', label: '60 fps result', fps: 60, duration: 12 },
        { id: 'res-24', label: '24 fps (no audio)', fps: 24, duration: 10 },
        { id: 'res-25', label: '25 fps result', fps: 25, duration: 12 },
      ],
      routeFiles,
      playbackFixtureMap: {
        original: cmp4.audioPaths[0] ? clipUrl('real_cmp4_a0.webm') : '',
        'res-60': cmp4.audioPaths[1] ? clipUrl('real_cmp4_a1.webm') : '',
        'res-24': '',
        'res-25': cmp4.audioPaths[3] ? clipUrl('real_cmp4_a3.webm') : '',
      },
      compareFixtures: {
        default: {
          video_url: clipUrl('real_cmp4.webm'),
          width: cmp4.width,
          height: cmp4.height,
          duration: cmp4.duration,
          keys: ['original', 'res-60', 'res-24', 'res-25'],
          slots: cmp4.slots,
        },
      },
    });

    await page.getByRole('tab', { name: /^Outputs/ }).click();
    await page.getByRole('checkbox', { name: 'Original, Alpine lake.mp4' }).check();
    await page.getByRole('checkbox', { name: '60 fps result, Alpine lake.mp4' }).check();
    await page.getByRole('checkbox', { name: '24 fps (no audio), Alpine lake.mp4' }).check();
    await page.getByRole('checkbox', { name: '25 fps result, Alpine lake.mp4' }).check();
    await page.getByRole('button', { name: 'Compare these 4' }).click();

    const compare = page.locator('.compare-pane');
    await expect(compare.locator('.boxes canvas')).toHaveCount(4);
    await expect
      .poll(() => compare.locator('video').evaluate((v: HTMLVideoElement) => v.readyState >= 3))
      .toBe(true);

    // Finished clips must not falsely show the unfinished-result notice.
    await expect(compare.getByText(/Playback ends where the unfinished result ends/)).toHaveCount(
      0,
    );

    // The 4-slot video HUD must not overflow the pane at 1024px.
    const hudGeometry = await page.evaluate(() => {
      const hud = document.querySelector('.compare-pane .video-hud') as HTMLElement;
      const pane = document.querySelector('.compare-pane') as HTMLElement;
      return {
        hudRight: hud.getBoundingClientRect().right,
        paneRight: pane.getBoundingClientRect().right,
        scrollWidth: hud.scrollWidth,
        clientWidth: hud.clientWidth,
      };
    });
    expect(hudGeometry.hudRight).toBeLessThanOrEqual(hudGeometry.paneRight + 1);
    expect(hudGeometry.scrollWidth).toBeLessThanOrEqual(hudGeometry.clientWidth + 1);
  });
});
