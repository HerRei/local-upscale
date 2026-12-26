import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { expect, test, type Page } from '@playwright/test';
import type { EditMemoryPreview } from '../src/lib/editing';
import { layoutFor } from '../src/lib/layoutMode';
import { openApp, openUpscalerLibrary, showPane } from './app';
import { emit, failDownload, progressDownload } from './fake-host';
import {
  areas,
  cutout,
  dim,
  editBatch,
  editBatchRunning,
  editRecipes,
  firstRun,
  glass,
  glassMid,
  grainy,
  kandinsky,
  dusty,
  faced,
  kandinskyMid,
  lettered,
  noisyClip,
  sectionClip,
  objects,
  photoTimes,
  qwenMac16,
  qwenMac36,
  ready,
  scratched,
  scratchedModel,
  sequence,
  shaky,
  slow,
  strength,
  tape,
  upscale,
  video,
  webpTooBig,
  windows,
  withOutputs,
} from './fixtures';

// Pixel baselines of the key screens, one set per browser, window size and platform
// (see snapshotPathTemplate): they catch layout and styling regressions that the
// behaviour tests cannot see. Update them with `npm run e2e:update` after a
// deliberate visual change and review the images in the diff.

const VIDEO_PIXELS_HIDDEN = fileURLToPath(new URL('./hide-video-pixels.css', import.meta.url));
const editMemoryCases = JSON.parse(
  readFileSync(new URL('../../tests/fixtures/edit_memory_cases.json', import.meta.url), 'utf8'),
) as { live: { name: string; results: EditMemoryPreview[] }[] };

async function settle(page: Page): Promise<void> {
  await page.evaluate(async () => {
    await document.fonts.ready;
    await Promise.all([...document.images].map((image) => image.decode().catch(() => {})));
  });
}

async function shoot(page: Page, name: string): Promise<void> {
  await settle(page);
  await expect(page).toHaveScreenshot(`${name}.png`);
}

/**
 * A screenshot of a page with a video in it, which pins down the player's interface and not the
 * pixels of the clip. The decoded frame is not a stable thing to compare: after a seek the engine
 * paints the new frame some time after `seeked`, WebKit and Chromium present neighbouring frames
 * of the clip under load, and a picture taken in between differs by a few hundred pixels from run
 * to run (or never settles, and the 7 s expectation times out). So the video's own pixels are
 * hidden (`visibility: hidden`, which keeps the layout, the split line and its handle, the bars
 * and the time readout in the picture) and the page is taken once every video is paused with its
 * seek done.
 */
async function shootStill(page: Page, name: string): Promise<void> {
  // WebKit sometimes leaves a seek on a clip unfinished (`seeking` stays true for good); seeking
  // to the time the video already reports finishes it, so do that when a seek takes over a second.
  await page.evaluate(
    () =>
      new Promise<void>((done, fail) => {
        const videos = [...document.querySelectorAll<HTMLVideoElement>('video')];
        const started = performance.now();
        const seekingSince = new Map<HTMLVideoElement, number>();
        const poll = () => {
          const now = performance.now();
          for (const video of videos) {
            if (!video.seeking) seekingSince.delete(video);
            else if (now - (seekingSince.get(video) ?? now) > 1000) {
              const target = Number(video.dataset.seekTarget);
              video.currentTime = Number.isFinite(target) ? target : video.currentTime;
              seekingSince.set(video, now);
            } else if (!seekingSince.has(video)) seekingSince.set(video, now);
          }
          if (videos.length > 0 && videos.every((v) => v.paused && !v.seeking && v.readyState >= 2))
            done();
          else if (now - started > 20_000) fail(new Error('the videos did not come to rest'));
          else setTimeout(poll, 100);
        };
        poll();
      }),
  );
  await settle(page);
  await expect(page).toHaveScreenshot(`${name}.png`, { stylePath: VIDEO_PIXELS_HIDDEN });
}

const recipeFixture = {
  task: 'upscale',
  model_id: 'span_photo_x4',
  output_scale: 4,
  tile_size: 512,
  halo: 32,
  precision: 'fp32',
  safe_memory: false,
};

const outputsTab = (page: Page) => page.getByRole('tab', { name: /^Outputs/ });
const pick = (page: Page, label: string) =>
  page.getByRole('checkbox', { name: `${label}, Alpine lake 1.jpg` }).check();

test.describe('screens @visual', () => {
  test('first run with the welcome note', async ({ page }) => {
    await openApp(page, firstRun);
    await shoot(page, 'first-run');
  });

  test('plan for a Quick upscale', async ({ page }) => {
    await openApp(page, ready);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await shoot(page, 'panel-photo');
  });

  test('plan with two fixes in front of the upscaler', async ({ page }) => {
    await openApp(page, ready);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    const noise = page.getByRole('checkbox', { name: 'Noise', exact: true });
    const blur = page.getByRole('checkbox', { name: 'Blur', exact: true });
    await noise.check();
    await blur.check();
    const blurValue = blur.locator('../..').locator('.fix-value');
    if ((await blurValue.getAttribute('aria-expanded')) === 'true') await blurValue.click();
    await expect(page.locator('.foot-plan')).toHaveAttribute('title', /Blur/);
    await shoot(page, 'panel-fixes');
    const noiseValue = noise.locator('../..').locator('.fix-value');
    if ((await noiseValue.getAttribute('aria-expanded')) !== 'true') await noiseValue.click();
    await shoot(page, 'panel-popover');
  });

  test('the Finish list opened with Dehalo and Natural sharpen ticked', async ({ page }) => {
    await openApp(page, lettered);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('checkbox', { name: 'Dehalo', exact: true }).check();
    const sharpen = page.getByRole('checkbox', { name: 'Natural sharpen', exact: true });
    await sharpen.check();
    const sharpenValue = sharpen.locator('../..').locator('.fix-value');
    if ((await sharpenValue.getAttribute('aria-expanded')) === 'true') await sharpenValue.click();
    await expect(page.locator('.foot-plan')).toHaveAttribute('title', /Natural sharpen/);
    await shoot(page, 'panel-finish');
  });

  test('the Finish list with Faces ticked and its popover open', async ({ page }) => {
    await openApp(page, faced);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('checkbox', { name: 'Faces', exact: true }).check();
    // The model and its detector together match Start's download total (72 MB).
    const facesValue = page.getByRole('button', { name: /^Faces options/ });
    await expect(facesValue).toContainText('70% · 72 MB');
    // Options open in a popover on click (U28), so ticking keeps the popover closed.
    await expect(facesValue).toHaveAttribute('aria-expanded', 'false');
    // The pointer would stay on the checkbox, and WebKit draws its hover state only sometimes.
    await page.mouse.move(0, 0);
    await shoot(page, 'panel-finish-faces');
    await facesValue.click();
    await expect(page.getByRole('slider', { name: 'Strength' })).toBeVisible();
    await expect(page.getByText('LocalSR Faces')).toBeVisible();
    await shoot(page, 'panel-finish-faces-popover');
  });

  test('the Film grain popover open', async ({ page }) => {
    await openApp(page, grainy);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    // The Finish list shows every row once one is ticked or the list was opened before.
    const more = page.getByRole('button', { name: /^More \(/ });
    if (await more.count()) await more.click();
    await page.getByRole('checkbox', { name: 'Film grain', exact: true }).check();
    // Ticking opens the options inline; a click would close them again.
    const grainValue = page.getByRole('button', { name: /^Film grain options/ });
    if ((await grainValue.getAttribute('aria-expanded')) !== 'true') await grainValue.click();
    await expect(page.getByRole('slider', { name: 'Size' })).toBeVisible();
    await shoot(page, 'panel-finish-grain');
  });

  test('the Finish list with Text ticked and Check… shown', async ({ page }) => {
    await openApp(page, lettered);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('checkbox', { name: 'Text', exact: true }).check();
    await expect(page.locator('.fix-value[data-paints="text"]')).toHaveText('Check…');
    await expect(page.locator('.foot-plan')).toHaveAttribute('title', /Text/);
    await shoot(page, 'panel-finish-text');
  });

  test('painting Text in the viewer with outlines, Text paint, and Not text hatch', async ({
    page,
  }) => {
    await openApp(page, {
      ...lettered,
      settings: { ...lettered.settings, step_stages: [{ step: 'text' }] },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.locator('.fix-value[data-paints="text"]').click();
    const bar = page.getByRole('toolbar', { name: 'Text' });
    await expect(bar.getByRole('button', { name: /2 lines/ })).toBeVisible();
    await expect(page.locator('.text-outlines .text-line-outline')).toHaveCount(2);
    const stage = (await page.locator('.image-stage').boundingBox())!;
    await page.mouse.move(stage.x + stage.width * 0.2, stage.y + stage.height * 0.25);
    await page.mouse.down();
    await page.mouse.move(stage.x + stage.width * 0.45, stage.y + stage.height * 0.25, {
      steps: 6,
    });
    await page.mouse.up();
    await bar.getByRole('radio', { name: 'Not text' }).click();
    await page.mouse.move(stage.x + stage.width * 0.55, stage.y + stage.height * 0.6);
    await page.mouse.down();
    await page.mouse.move(stage.x + stage.width * 0.8, stage.y + stage.height * 0.6, { steps: 6 });
    await page.mouse.up();
    await expect(page.locator('.mask-paint .exclude-tint')).toBeVisible();
    await page.mouse.move(0, 0, { steps: 8 });
    await expect(page.locator('.brush-ring')).toHaveCount(0);
    await expect(page.locator('.zoom-hud')).not.toHaveClass(/shown/);
    await shoot(page, 'paint-text');
  });

  test('painting Text when detection failed with Try again', async ({ page }) => {
    await openApp(page, {
      ...lettered,
      textDetect: { fail: 'The text detector could not be installed.' },
      settings: { ...lettered.settings, step_stages: [{ step: 'text' }] },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.locator('.fix-value[data-paints="text"]').click();
    const bar = page.getByRole('toolbar', { name: 'Text' });
    await expect(bar.getByRole('status')).toContainText('Could not search for text.');
    await page.mouse.move(0, 0, { steps: 8 });
    await expect(page.locator('.zoom-hud')).not.toHaveClass(/shown/);
    await shoot(page, 'paint-text-failed');
  });

  test('Text bar with the sensitivity stops popover open', async ({ page }) => {
    await openApp(page, {
      ...lettered,
      settings: { ...lettered.settings, step_stages: [{ step: 'text' }] },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.locator('.fix-value[data-paints="text"]').click();
    const bar = page.getByRole('toolbar', { name: 'Text' });
    await bar.getByRole('button', { name: /2 lines/ }).click();
    await expect(page.getByRole('radiogroup', { name: 'Sensitivity' })).toBeVisible();
    await page.mouse.move(0, 0, { steps: 8 });
    await expect(page.locator('.zoom-hud')).not.toHaveClass(/shown/);
    await shoot(page, 'paint-text-find');
  });

  test('the Custom size popover for a size in pixels, and for a print size', async ({ page }) => {
    await openApp(page, ready);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('radio', { name: 'Custom' }).click();
    const long = page.getByRole('textbox', { name: 'Long edge' });
    await long.fill('5120');
    await page.keyboard.press('Enter');
    await expect(
      page.getByRole('group', { name: 'Size', exact: true }).getByRole('status'),
    ).toHaveText('5120 × 3414 px · ×3.2');
    await shoot(page, 'panel-size-custom');
    await page.getByRole('combobox', { name: 'Kind of size' }).selectOption('print');
    await expect(page.getByRole('textbox', { name: 'Width' })).toHaveValue('20');
    await shoot(page, 'panel-size-print');
  });

  test('a size WebP cannot store, refused in the popover and in the foot', async ({ page }) => {
    await openApp(page, webpTooBig);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await expect(page.locator('.panel-foot .inline-warning')).toBeVisible();
    await shoot(page, 'panel-size-limit-foot');
    await page.getByRole('radio', { name: 'Custom' }).click();
    await page.getByRole('textbox', { name: 'Long edge' }).fill('20000');
    await page.keyboard.press('Enter');
    await expect(page.getByRole('textbox', { name: 'Long edge' })).toHaveAttribute(
      'aria-invalid',
      'true',
    );
    await shoot(page, 'panel-size-limit');
  });

  test('plan with the background removed', async ({ page }) => {
    await openApp(page, cutout);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('checkbox', { name: 'Remove background', exact: true }).check();
    await expect(page.locator('.foot-plan')).toHaveAttribute('title', /^Background/);
    await shoot(page, 'panel-background');
  });

  test('plan with double rate', async ({ page }) => {
    await openApp(page, tape);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page
      .getByRole('combobox', { name: 'Scan' })
      .selectOption({ label: 'Double rate · 50 fps' });
    await expect(page.locator('.foot-plan')).toHaveAttribute('title', /^Deinterlace to 50 fps/);
    await shoot(page, 'panel-scan');
  });

  test('a video with Temporal denoise ticked and its popover open', async ({ page }) => {
    await openApp(page, noisyClip);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    const row = page.getByRole('checkbox', { name: 'Temporal denoise', exact: true });
    await row.check();
    const value = row.locator('../..').locator('.fix-value');
    if ((await value.getAttribute('aria-expanded')) !== 'true') await value.click();
    await expect(page.getByRole('slider', { name: 'Strength' })).toBeVisible();
    await shootStill(page, 'panel-temporal');
  });

  test('Your video with the Source rate of an image sequence', async ({ page }) => {
    await openApp(page, sequence);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await expect(page.getByRole('combobox', { name: 'Source rate' })).toBeVisible();
    await shoot(page, 'panel-sequence');
  });

  test('The area of Noise: the row with its ring and popover, and the paint bar with Invert', async ({
    page,
  }) => {
    await openApp(page, areas);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('checkbox', { name: 'Noise', exact: true }).check();
    const value = page.locator('.fix-row[data-step="noise"] .fix-value');
    if ((await value.getAttribute('aria-expanded')) !== 'true') await value.click();
    await page.getByRole('button', { name: 'Paint…' }).click();
    const bar = page.getByRole('toolbar', { name: 'Noise: area' });
    await expect(bar).toBeVisible();
    const box = (await page.locator('.canvas-well').boundingBox())!;
    await page.mouse.move(box.x + box.width * 0.3, box.y + box.height * 0.4);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width * 0.6, box.y + box.height * 0.45, { steps: 6 });
    await page.mouse.up();
    await expect(value.locator('.area-mark')).toHaveCount(1);
    await page.mouse.move(0, 0);
    await shoot(page, 'paint-area');
    await bar.getByRole('button', { name: 'Done' }).click();
    await showPane(page, 'enhance');
    if ((await value.getAttribute('aria-expanded')) !== 'true') await value.click();
    await expect(value.locator('.area-mark')).toHaveCount(1);
    await expect(page.getByRole('group', { name: 'Noise options' })).toContainText('Painted');
    await page.mouse.move(0, 0);
    await shoot(page, 'panel-area');
  });

  test('The section of a video: the bar and the range on the timeline', async ({ page }) => {
    await openApp(page, noisyClip);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('checkbox', { name: 'Temporal denoise', exact: true }).check();
    await showPane(page, 'preview');
    await expect(page.locator('.video-loading')).toHaveCount(0);
    const previewButton = page.locator('.status-bar .foot-preview-btn');
    await previewButton.click();
    await page.getByRole('slider', { name: 'Section start' }).focus();
    await page.keyboard.press('Shift+ArrowRight');
    await page.getByRole('slider', { name: 'Section end' }).focus();
    await page.keyboard.press('Shift+ArrowLeft');
    await expect(page.getByRole('group', { name: 'Preview section' })).toContainText(
      'Section 0:01.0 – 0:03.0 · 2.0 s',
    );
    await previewButton.focus();
    await page.mouse.move(0, 0);
    await shootStill(page, 'section-range');
  });

  test('The section of a video: ready to run, and the result on Split', async ({ page }) => {
    await openApp(page, sectionClip);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    // The foot's Time row comes with the first estimate and takes 32 px from the inspector. Tick
    // the row only once it is there: `check()` scrolls the row into view, and against the taller
    // inspector it stopped at the old scroll end, 26 px short of the picture's position.
    await expect(page.locator('.foot-cost .foot-cost-value')).toBeVisible();
    await page.getByRole('checkbox', { name: 'Temporal denoise', exact: true }).check();
    await showPane(page, 'preview');
    await expect(page.locator('.video-loading')).toHaveCount(0);
    const previewButton = page.locator('.status-bar .foot-preview-btn');
    await previewButton.click();
    await page.getByRole('slider', { name: 'Section start' }).focus();
    await page.keyboard.press('Shift+ArrowRight');
    await page.getByRole('slider', { name: 'Section end' }).focus();
    await page.keyboard.press('Shift+ArrowLeft');
    const bar = page.getByRole('group', { name: 'Preview section' });
    await expect(previewButton).toHaveAccessibleName(/^Preview · about \d+ s$/);
    await previewButton.focus();
    await page.mouse.move(0, 0);
    await shootStill(page, 'section-ready');
    await previewButton.click();
    await expect(
      page
        .getByRole('radiogroup', { name: 'Comparison view' })
        .getByRole('radio', { name: 'Split' }),
    ).toBeEnabled();
    await expect(page.locator('.video-loading')).toHaveCount(0);
    // A still frame: pause the loop and look at the same moment of both videos.
    await page.getByRole('button', { name: 'Pause comparison' }).click();
    // Seek through the player's own slider, so that the original follows with its offset.
    await page.getByRole('slider', { name: 'Video position' }).fill('1');
    await page.mouse.move(0, 0);
    await shootStill(page, 'section-done');
  });

  test('Remove objects: the row ticked and the paint bar with its Fill list', async ({ page }) => {
    await openApp(page, objects);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('checkbox', { name: 'Remove objects', exact: true }).check();
    await expect(page.getByRole('toolbar', { name: 'Remove objects' })).toBeVisible();
    await page.mouse.move(0, 0);
    await shoot(page, 'paint-remove');
    // One object painted and Done: the row reads 1 area.
    const box = (await page.locator('.canvas-well').boundingBox())!;
    await page.mouse.move(box.x + box.width * 0.4, box.y + box.height * 0.5);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width * 0.5, box.y + box.height * 0.55, { steps: 6 });
    await page.mouse.up();
    await page
      .getByRole('toolbar', { name: 'Remove objects' })
      .getByRole('button', { name: 'Done' })
      .click();
    await showPane(page, 'enhance');
    await expect(page.locator('.fix-value[data-paints="remove"]')).toHaveText('1 area');
    await page.mouse.move(0, 0);
    await shoot(page, 'panel-remove');
  });

  for (const many of [false, true]) {
    test(`Find marks: the popover after a search${many ? ' with many marks' : ''}`, async ({
      page,
    }) => {
      await openApp(page, many ? { ...dusty, dust: { count: 900, many: true } } : dusty);
      await showPane(page, 'enhance');
      await page.getByRole('button', { name: 'Not now' }).click();
      await page.getByRole('checkbox', { name: 'Dust & scratches', exact: true }).check();
      await page.locator('.fix-value[data-paints="repair"]').click();
      const bar = page.getByRole('toolbar', { name: 'Dust & scratches' });
      await bar.getByRole('button', { name: /^(Find…|\d+ marks?)/ }).click();
      await page.getByRole('button', { name: 'Find marks', exact: true }).click();
      await expect(bar.getByRole('button', { name: /^\d+ marks?/ })).toBeVisible();
      // The pointer leaves the viewer, and its zoom bar fades out before the picture is taken.
      await page.mouse.move(0, 0, { steps: 8 });
      await expect(page.locator('.zoom-hud')).not.toHaveClass(/shown/);
      await shoot(page, many ? 'paint-find-many' : 'paint-find');
    });
  }

  test('plan with Stabilise, the band in the viewer', async ({ page }) => {
    await openApp(page, shaky);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    const stabilise = page.getByRole('checkbox', { name: 'Stabilise', exact: true });
    await stabilise.check();
    const stabiliseValue = stabilise.locator('../..').locator('.fix-value');
    if ((await stabiliseValue.getAttribute('aria-expanded')) !== 'true')
      await stabiliseValue.click();
    await expect(page.locator('.crop-guide')).toHaveCount(1);
    await expect(page.locator('.foot-plan')).toHaveAttribute('title', /^Stabilise/);
    await shoot(page, 'panel-stabilise');
  });

  test('plan with Dust & scratches on a photo with three marks', async ({ page }) => {
    await openApp(page, scratched);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('checkbox', { name: 'Dust & scratches', exact: true }).check();
    await expect(page.locator('.fix-value[data-paints]')).toHaveText('3 marks');
    await expect(page.locator('.foot-plan')).toHaveAttribute('title', /^Dust & scratches → /);
    await shoot(page, 'panel-dust');
  });

  test('plan with Dust & scratches that has to download its model', async ({ page }) => {
    await openApp(page, scratchedModel);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('checkbox', { name: 'Dust & scratches', exact: true }).check();
    await expect(page.locator('.fix-value[data-paints]')).toHaveText('3 marks');
    await expect(page.locator('.foot-plan')).toHaveAttribute('title', /^Dust & scratches → /);
    await expect(
      page.getByRole('button', { name: 'Download 28 MB, then upscale all 2' }),
    ).toBeVisible();
    await shoot(page, 'panel-dust-download');
  });

  test('painting Dust & scratches in the viewer', async ({ page }) => {
    await openApp(page, scratched);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('checkbox', { name: 'Dust & scratches', exact: true }).check();
    await page.locator('.fix-value[data-paints]').click();
    await expect(page.getByRole('toolbar', { name: 'Dust & scratches' })).toBeVisible();
    await expect(page.locator('.mask-paint path')).toHaveCount(3);
    await page.mouse.move(0, 0);
    await expect(page.locator('.brush-ring')).toHaveCount(0);
    await shoot(page, 'viewer-paint');
  });

  test('the Noise list under its row, with the strength and a model to download', async ({
    page,
  }) => {
    await openApp(page, strength);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    const noise = page.getByRole('checkbox', { name: 'Noise', exact: true });
    await noise.check();
    const noiseValue = noise.locator('../..').locator('.fix-value');
    if ((await noiseValue.getAttribute('aria-expanded')) !== 'true') await noiseValue.click();
    await expect(
      page
        .getByRole('group', { name: 'Noise options' })
        .getByRole('menu', { name: 'Model for Noise' }),
    ).toBeVisible();
    await page.mouse.move(0, 0);
    await shoot(page, 'panel-picker-noise');
  });

  test('the Upscale row opens the shared ModelPicker', async ({ page }) => {
    await openApp(page, ready);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    const upscale = page.getByRole('region', { name: 'Upscale' });
    await upscale.getByRole('button', { name: /^Upscale model,/ }).click();
    await expect(
      page.getByRole('group', { name: 'Upscale model options' }).getByRole('menu', {
        name: 'Upscale model',
      }),
    ).toBeVisible();
    await page.mouse.move(0, 0);
    await shoot(page, 'panel-picker-upscaler');
  });

  test('plan with Noise at Light', async ({ page }) => {
    await openApp(page, strength);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    const noise = page.getByRole('checkbox', { name: 'Noise', exact: true });
    await noise.check();
    const noiseValue = noise.locator('../..').locator('.fix-value');
    if ((await noiseValue.getAttribute('aria-expanded')) !== 'true') await noiseValue.click();
    await page
      .getByRole('radiogroup', { name: 'Strength' })
      .getByRole('radio', { name: 'Light' })
      .click();
    await expect(page.locator('.foot-plan')).toHaveAttribute('title', /Noise \(light\)/);
    await shoot(page, 'panel-strength');
  });

  test('plan with a model chosen for this job: the changed line, Reset and the mark', async ({
    page,
  }) => {
    await openApp(page, ready);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await openUpscalerLibrary(page);
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library
      .getByRole('button', { name: /^HAT-L/ })
      .first()
      .click();
    await library.getByRole('button', { name: 'Use for this job' }).click();
    await expect(page.locator('.preset-meta-copy')).toContainText('1 custom');
    const noise = page.getByRole('checkbox', { name: 'Noise', exact: true });
    await noise.check();
    const noiseValue = noise.locator('../..').locator('.fix-value');
    if ((await noiseValue.getAttribute('aria-expanded')) === 'true') await noiseValue.click();
    await expect(page.locator('.preset-meta-copy')).toContainText('1 custom');
    await page.locator('.preset-meta-copy').scrollIntoViewIfNeeded();
    await page.mouse.move(0, 0);
    await shoot(page, 'panel-changed');
  });

  test('plan with Low light that has to download its model', async ({ page }) => {
    await openApp(page, dim);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    const lowLight = page.getByRole('checkbox', { name: 'Low light', exact: true });
    await lowLight.check();
    const lowLightValue = lowLight.locator('../..').locator('.fix-value');
    if ((await lowLightValue.getAttribute('aria-expanded')) === 'true') await lowLightValue.click();
    await expect(page.locator('.fix-value').filter({ hasText: '50% · 8 MB' })).toHaveCount(1);
    await expect(page.locator('.foot-plan')).toHaveAttribute('title', /^Low light/);
    await expect(page.getByRole('button', { name: 'Download 8 MB, then upscale' })).toBeVisible();
    await shoot(page, 'panel-lowlight');
  });

  test('plan with Low light, the strength popover open at 50 %', async ({ page }) => {
    await openApp(page, { ...dim, installed: [...(dim.installed ?? []), 'cidnet_lowlight'] });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    const lowLight = page.getByRole('checkbox', { name: 'Low light', exact: true });
    await lowLight.check();
    const lowLightValue = lowLight.locator('../..').locator('.fix-value');
    if ((await lowLightValue.getAttribute('aria-expanded')) !== 'true') await lowLightValue.click();
    await expect(page.getByRole('slider', { name: 'Strength' })).toHaveValue('50');
    await expect(page.locator('.foot-plan')).toHaveAttribute('title', /^Low light/);
    await shoot(page, 'panel-lowlight-strength');
  });

  test('plan with Reflections that has to download its model', async ({ page }) => {
    await openApp(page, glass);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    const reflections = page.getByRole('checkbox', { name: 'Reflections', exact: true });
    await reflections.check();
    const reflectionsValue = reflections.locator('../..').locator('.fix-value');
    if ((await reflectionsValue.getAttribute('aria-expanded')) === 'true')
      await reflectionsValue.click();
    await expect(reflectionsValue).toHaveText('Medium · 10.2 GB');
    await expect(reflectionsValue).toHaveAccessibleName(
      'Reflections options, WindowSeat · Medium · 10.2 GB',
    );
    await expect(page.locator('.foot-plan')).toHaveAttribute('title', /^Reflections/);
    await expect(
      page.getByRole('button', { name: 'Download 10.2 GB, then upscale' }),
    ).toBeVisible();
    await shoot(page, 'panel-reflections');
  });

  test('Reflections, the sizes popover on a 12 GB card with Medium checked and Large disabled', async ({
    page,
  }) => {
    await openApp(page, glassMid);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    const reflections = page.getByRole('checkbox', { name: 'Reflections', exact: true });
    await reflections.check();
    const reflectionsValue = reflections.locator('../..').locator('.fix-value');
    if ((await reflectionsValue.getAttribute('aria-expanded')) !== 'true')
      await reflectionsValue.click();
    const sizes = page.getByRole('radiogroup', { name: 'Model size' });
    await expect(sizes.getByRole('radio', { name: 'Medium' })).toBeChecked();
    await expect(sizes.getByRole('radio', { name: 'Large' })).toBeDisabled();
    await expect(page.locator('.foot-plan')).toHaveAttribute('title', /^Reflections/);
    await shoot(page, 'panel-reflections-sizes');
  });

  test('plan with Kandinsky ImageSR chosen and not downloaded', async ({ page }) => {
    await openApp(page, kandinsky);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await expect(page.locator('.upscale-model-name-text')).toHaveText('Kandinsky ImageSR 2.0 Q8');
    await expect(
      page.getByRole('radiogroup', { name: 'Creativity' }).getByRole('radio', { name: 'Balanced' }),
    ).toHaveAttribute('aria-checked', 'true');
    await expect(page.getByRole('button', { name: 'Download 4.4 GB, then upscale' })).toBeVisible();
    // At 1024 × 700 the new line is under the fold of the scrolling body.
    await page.locator('.creativity-row').scrollIntoViewIfNeeded();
    await shoot(page, 'panel-kandinsky');
  });

  test('Kandinsky ImageSR, the Creativity radios with Balanced checked', async ({ page }) => {
    await openApp(page, {
      ...kandinsky,
      installed: [...(kandinsky.installed ?? []), 'kandinsky_imagesr_2_q8'],
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.locator('.creativity-row').scrollIntoViewIfNeeded();
    // Creativity is an inline row of three stops now, not a popover.
    await expect(
      page.getByRole('radiogroup', { name: 'Creativity' }).getByRole('radio', { name: 'Balanced' }),
    ).toBeChecked();
    await shoot(page, 'panel-kandinsky-creativity');
  });

  test('Outputs tab with two ticked results', async ({ page }) => {
    await openApp(page, withOutputs);
    await outputsTab(page).click();
    await pick(page, 'Original');
    await pick(page, 'HAT-S ×4');
    await expect(page.getByText('2 of 4 chosen')).toBeVisible();
    await shoot(page, 'outputs-picked');
  });

  test('Compare with the slider', async ({ page }) => {
    await openApp(page, withOutputs);
    await outputsTab(page).click();
    await pick(page, 'Original');
    await pick(page, 'HAT-S ×4');
    await page.getByRole('button', { name: 'Compare these 2' }).click();
    await expect(page.getByRole('slider')).toBeVisible();
    await shoot(page, 'compare-slider');
  });

  test('Compare with four boxes', async ({ page }) => {
    await openApp(page, withOutputs);
    await outputsTab(page).click();
    for (const label of ['Original', 'SPAN ×4', 'HAT-S ×4', 'RealESRGAN ×4'])
      await pick(page, label);
    await page.getByRole('button', { name: 'Compare these 4' }).click();
    await expect(
      page.getByRole('list', { name: 'Compared items' }).getByRole('listitem'),
    ).toHaveCount(4);
    await shoot(page, 'compare-boxes');
  });

  test('Advanced settings on a Mac', async ({ page }) => {
    await openApp(page, ready);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.locator('.foot-plan').click();
    await page.locator('#device').scrollIntoViewIfNeeded();
    await shoot(page, 'panel-plan-sheet-mac');
  });

  test('Advanced settings with two GPU routes', async ({ page }) => {
    await openApp(page, { ...windows, worker: 'ready' });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.locator('.foot-plan').click();
    await page.locator('#device').scrollIntoViewIfNeeded();
    await shoot(page, 'panel-plan-sheet-windows');
  });

  test('Advanced settings for video with interpolation', async ({ page }) => {
    await openApp(page, video);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await shoot(page, 'panel-video');
    await page.locator('.foot-output').click();
    await shoot(page, 'panel-output-sheet-video');
  });

  test('the Output sheet of a video with HDR10 chosen', async ({ page }) => {
    await openApp(page, video);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.locator('.foot-output').click();
    await page.locator('#hdr-output').selectOption('pq');
    await expect(page.getByRole('slider', { name: 'HDR strength' })).toBeVisible();
    await shoot(page, 'panel-output-hdr');
  });

  test('Frames at 2× slower', async ({ page }) => {
    await openApp(page, slow);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await expect(page.locator('#frame-rate')).toHaveValue('slow:x2');
    await shoot(page, 'panel-slow-motion');
  });

  test('download waiting for Edit start', async ({ page }) => {
    await page.clock.install();
    await openApp(page, {
      ...upscale,
      task: 'edit',
      worker: 'ready',
      features: ['image_edit'],
      editRuntime: '/fixture/sd-cli',
      settings: { edit_model_id: 'flux2_klein_4b_q4_0' },
      installed: [],
      concurrentDownloads: true,
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByLabel('What to change', { exact: true }).fill('Add snow');
    await page.getByRole('button', { name: 'Download 5.3 GB, then edit' }).click();
    for (let pct = 5; pct <= 9; pct += 1) {
      await progressDownload(page, 'flux2_klein_4b_q4_0', pct);
      if (pct < 9) await page.clock.runFor(2_000);
    }
    await expect(page.locator('.status-detail')).toContainText('then edit');
    await shoot(page, 'download-waiting');
  });

  test('several downloads running for Blur and Noise', async ({ page }) => {
    await page.clock.install();
    await openApp(page, { ...ready, installed: [], concurrentDownloads: true });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('checkbox', { name: 'Blur', exact: true }).check();
    await page.getByRole('checkbox', { name: 'Noise', exact: true }).check();
    await page.getByRole('button', { name: /^Download .*, then upscale$/ }).click();
    await progressDownload(page, 'nafnet_gopro_deblur', 80);
    await progressDownload(page, 'denoise_realplksr_1x', 12);
    await progressDownload(page, 'localsr_quick_x4_v1', 33);
    await expect(page.locator('.status-copy strong')).toContainText('Downloading 3 models');
    await shoot(page, 'download-several');
  });

  test('download interrupted in the status bar', async ({ page }) => {
    await openApp(page, {
      ...upscale,
      task: 'edit',
      worker: 'ready',
      features: ['image_edit'],
      editRuntime: '/fixture/sd-cli',
      settings: { edit_model_id: 'flux2_klein_4b_q4_0' },
      installed: [],
      concurrentDownloads: true,
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByLabel('What to change', { exact: true }).fill('Add snow');
    await page.getByRole('button', { name: 'Download 5.3 GB, then edit' }).click();
    await progressDownload(page, 'flux2_klein_4b_q4_0', 24);
    await failDownload(page, 'flux2_klein_4b_q4_0', 'network timeout', { reason: 'offline' });
    await expect(page.locator('.status-copy strong')).toHaveText('Download interrupted');
    await shoot(page, 'download-failed');
  });

  test('library downloads tray with active, waiting and failed items', async ({ page }) => {
    await page.clock.install();
    await openApp(page, { ...ready, installed: [], concurrentDownloads: true });
    await emit(page, 'native-menu-action', 'view.models');
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library.getByRole('button', { name: /^Upscale photos/ }).click();
    for (const label of [
      /HAT-L ×4 ImageNet/,
      /SwinIR ×4 Real/,
      /HAT-S ×4/,
      /Real-ESRGAN ×4/,
      /RealPLKSR ×4 NomosWebPhoto/,
    ]) {
      await library.getByRole('button', { name: label }).click();
      await library.getByRole('button', { name: /^Download / }).click();
    }
    for (let pct = 5; pct <= 10; pct += 1) {
      await progressDownload(page, 'hat_l_x4_imagenet', pct);
      if (pct < 10) await page.clock.runFor(2_000);
    }
    await progressDownload(page, 'swinir_m_real_x4_gan', 30);
    await failDownload(page, 'swinir_m_real_x4_gan', 'network timeout', { reason: 'offline' });
    await progressDownload(page, 'hat_s_x4', 45);
    await expect(library.getByRole('region', { name: 'Model downloads' })).toContainText(
      'Downloads · 3 active · 1 waiting',
    );
    await shoot(page, 'library-downloads');
  });

  test('library example: DDColor, the whole photo, with About this picture open', async ({
    page,
  }) => {
    await openApp(page, ready);
    await emit(page, 'native-menu-action', 'view.models');
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library.getByRole('button', { name: /^Fix noise, blur, JPEG, colour/ }).click();
    await library.getByRole('button', { name: /^DDColor/ }).click();
    await expect(library.getByRole('radio', { name: 'Whole' })).toHaveAttribute(
      'aria-checked',
      'true',
    );
    await library.getByRole('button', { name: 'About this picture' }).click();
    await page.mouse.move(0, 0);
    await shoot(page, 'library-example-whole');
  });

  test('library example: the cut-out of BiRefNet on the checkered background', async ({ page }) => {
    await openApp(page, {
      ...cutout,
      installed: [...(cutout.installed ?? []), 'birefnet_general'],
    });
    await emit(page, 'native-menu-action', 'view.models');
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library.getByRole('button', { name: /^Installed/ }).click();
    await library.getByRole('button', { name: /^BiRefNet/ }).click();
    await expect(library.locator('.example-frame.checker')).toBeVisible();
    await page.mouse.move(0, 0);
    await shoot(page, 'library-example-cutout');
  });

  test('library example: a video model shows one frame', async ({ page }) => {
    await openApp(page, ready);
    await emit(page, 'native-menu-action', 'view.models');
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library.getByRole('button', { name: /^Video/ }).click();
    await library.getByRole('button', { name: /^FlashVSR v1\.1\b/ }).click();
    await expect(library.getByText('Example · one video frame')).toBeVisible();
    await page.mouse.move(0, 0);
    await shoot(page, 'library-video-example');
  });

  test('library example: HAT-S flipped to HAT-L, with the source behind About this picture', async ({
    page,
  }) => {
    await openApp(page, ready);
    await emit(page, 'native-menu-action', 'view.models');
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library.getByRole('button', { name: /^Upscale photos/ }).click();
    await library.getByRole('button', { name: /^HAT-S ×4/ }).click();
    await library.getByRole('radio', { name: 'Large' }).click();
    await library.getByRole('button', { name: 'About this picture' }).click();
    await page.mouse.move(0, 0);
    await shoot(page, 'library-example-sizes');
  });

  test('library photo times: measured, estimate and none, HAT-S with its sizes', async ({
    page,
  }) => {
    await openApp(page, photoTimes);
    await emit(page, 'native-menu-action', 'view.models');
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library.getByRole('button', { name: /^Upscale photos/ }).click();
    await library.getByRole('button', { name: /^HAT-S ×4/ }).click();
    await expect(library.getByRole('radio', { name: 'Large' })).toBeVisible();
    await library
      .getByRole('list', { name: 'Sizes of this model' })
      .evaluate((list) => list.scrollIntoView({ block: 'center' }));
    await page.mouse.move(0, 0);
    await shoot(page, 'library-photo-times');
  });

  test('library with no speeds: empty cells and an empty head', async ({ page }) => {
    await openApp(page, { ...ready, relativeTime: {} });
    await emit(page, 'native-menu-action', 'view.models');
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library.getByRole('button', { name: /^Upscale photos/ }).click();
    await library.getByRole('button', { name: /^HAT-S ×4/ }).click();
    await expect(library.getByText('No time yet', { exact: true })).toBeVisible();
    await library
      .getByRole('list', { name: 'Sizes of this model' })
      .evaluate((list) => list.scrollIntoView({ block: 'center' }));
    await page.mouse.move(0, 0);
    await shoot(page, 'library-no-times');
  });

  test('library edit sizes: Qwen Balanced with the picture and six sizes', async ({ page }) => {
    const preview = editMemoryCases.live.find(
      (entry) => entry.name === 'Mac 36 Qwen Balanced busy',
    )!;
    await openApp(page, {
      ...qwenMac36,
      features: [...(qwenMac36.features ?? []), 'edit_memory_preview'],
      settings: { ...qwenMac36.settings, edit_max_dimension: 768 },
      editMemoryPreviews: preview.results,
    });
    await emit(page, 'native-menu-action', 'view.models');
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library.getByRole('button', { name: /^Edit with a prompt/ }).click();
    await library.getByRole('button', { name: /^Qwen Image Edit 2511/ }).click();
    const quants = library.getByRole('list', { name: 'Sizes of this model' });
    await quants.getByRole('button', { name: /^Balanced, Q4_K_M/ }).click();
    const blocked = preview.results.find((entry) => entry.model_id === 'qwen_edit_2511_q4_k_m')!;
    const memoryNote = library.getByText(blocked.message, { exact: true });
    await expect(memoryNote).toBeVisible();
    // Too heavy here, but it can still be downloaded, for example to move it to another computer.
    const download = library.getByRole('button', { name: /^Download 19/ });
    await expect(download).toBeEnabled();
    await expect(download).toHaveAttribute('title', /You can still download it/);
    await memoryNote.scrollIntoViewIfNeeded();
    await page.mouse.move(0, 0);
    await shoot(page, 'library-edit-sizes');
  });

  test('Edit Expert settings on Windows CUDA', async ({ page }) => {
    await openApp(page, {
      devices: 'cuda',
      platform: 'Win32',
      photos: 1,
      task: 'edit',
      worker: 'ready',
      editRuntime: '/fixture/sd-cli',
      features: ['image_edit', 'edit_placement', 'edit_expert'],
      installed: ['flux2_klein_4b_q4_0'],
      settings: {
        edit_model_id: 'flux2_klein_4b_q4_0',
        edit_max_dimension: 1024,
        edit_vram_limit_mb: 11264,
        edit_allow_any_size: true,
      },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('button', { name: /^Advanced/ }).click();
    await page.locator('#edit-expert').click();
    await page.locator('#edit-expert-reset').scrollIntoViewIfNeeded();
    await page.mouse.move(0, 0);
    await shoot(page, 'edit-expert-windows');
  });

  test('Edit quality on a 16 GB Mac, Quick checked, model and file to download', async ({
    page,
  }) => {
    await openApp(page, qwenMac16);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page
      .getByLabel('What to change', { exact: true })
      .fill('Add natural colour to this black-and-white photo');
    await expect(page.getByRole('switch', { name: 'Lightning' })).toBeChecked();
    await expect(page.getByRole('button', { name: 'Download 12.4 GB, then edit' })).toBeVisible();
    await page.mouse.move(0, 0);
    await shoot(page, 'edit-quality-mac');
  });

  test('Edit with FLUX.2 klein has no Lightning switch', async ({ page }) => {
    await openApp(page, {
      ...qwenMac16,
      settings: { ...qwenMac16.settings, edit_model_id: 'flux2_klein_4b_q4_0' },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page
      .getByLabel('What to change', { exact: true })
      .fill('Add natural colour to this black-and-white photo');
    // FLUX.2 klein has no Lightning add-on, so the Lightning switch is not offered.
    await expect(page.getByRole('switch', { name: 'Lightning' })).toHaveCount(0);
    await page.mouse.move(0, 0);
    await shoot(page, 'edit-quality-fixed');
  });

  test('Edit quality with everything installed and Advanced open, Steps disabled', async ({
    page,
  }) => {
    await openApp(page, {
      ...qwenMac16,
      installed: ['qwen_edit_2511_q2_k', 'qwen_edit_2511_lightning_4step'],
      features: [...(qwenMac16.features ?? []), 'edit_memory_preview'],
      settings: { ...qwenMac16.settings, edit_max_dimension: 0 },
      editMemoryPreviews: editMemoryCases.live.find((entry) => entry.name === 'Mac 16 Qwen Quick')!
        .results,
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page
      .getByLabel('What to change', { exact: true })
      .fill('Add natural colour to this black-and-white photo');
    await page.getByRole('button', { name: /^Advanced/ }).click();
    await expect(page.locator('#edit-steps')).toBeDisabled();
    await expect(page.locator('#edit-size option:checked')).toHaveText('Automatic · 512 px');
    await page.locator('#edit-steps').scrollIntoViewIfNeeded();
    // At 1440 the panel's lower edge would cut through the Name row's file name: scroll the panel
    // to its end, so the Advanced controls and the whole output box show. Where the row lies wholly
    // below the edge (1024), the picture stays as it is.
    await page
      .locator('.inspector-scroll .directory-field:has(.directory-path.name)')
      .evaluate((row) => {
        const panel = row.closest('.inspector-scroll')!;
        const edge = panel.getBoundingClientRect().bottom;
        const box = row.getBoundingClientRect();
        if (box.top < edge && box.bottom > edge) panel.scrollTop = panel.scrollHeight;
      });
    await shoot(page, 'edit-quality-advanced');
  });

  test('Model library, Qwen Lightning 4-step mode is checked', async ({ page }) => {
    await openApp(page, qwenMac16);
    await emit(page, 'native-menu-action', 'view.models');
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library.getByRole('button', { name: /^Edit with a prompt/ }).click();
    // Lightning is a checkbox in the details of the chosen Qwen family, not a row of its own.
    const lightning = library.getByRole('checkbox', { name: /^Lightning 4-step mode/ });
    await lightning.scrollIntoViewIfNeeded();
    await expect(lightning).toBeChecked();
    await shoot(page, 'library-edit-lightning');
  });

  test('Model library, the WindowSeat sizes with Large selected', async ({ page }) => {
    await openApp(page, glass);
    await emit(page, 'native-menu-action', 'view.models');
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library.getByRole('button', { name: /^Fix noise, blur, JPEG, colour/ }).click();
    const familyRow = library.getByRole('button', { name: /^WindowSeat\s*3 sizes/ });
    await familyRow.scrollIntoViewIfNeeded();
    await familyRow.click();
    const largeSize = library
      .getByRole('list', { name: 'Sizes of this model' })
      .getByRole('button', { name: /^Large, Q4/ });
    await largeSize.click();
    await expect(library.getByRole('heading', { name: 'WindowSeat' })).toBeVisible();
    await expect(largeSize).toHaveAttribute('aria-current', 'true');
    await shoot(page, 'library-reflections');
  });

  test('Model library, Kandinsky ImageSR with Q8 chosen and BF16 too big for the card', async ({
    page,
  }) => {
    await openApp(page, kandinskyMid);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await openUpscalerLibrary(page);
    const library = page.getByRole('dialog', { name: 'Model library' });
    await expect(library.getByText('Generative · Labs')).toBeVisible();
    const familyRow = library.getByRole('button', { name: /^Kandinsky ImageSR 2\.0(?! Flash)/ });
    await expect(familyRow).toContainText('Chosen');
    await expect(familyRow).toHaveAttribute('aria-pressed', 'true');
    const quants = library.getByRole('list', { name: 'Sizes of this model' }).getByRole('button');
    await expect(quants).toHaveCount(2);
    await expect(quants.nth(0)).toHaveAttribute('aria-current', 'true');
    await expect(quants.nth(1)).toContainText('graphics card 16 GB+ · Mac 24 GB+');
    await expect(library.getByRole('heading', { name: 'Kandinsky ImageSR 2.0' })).toBeVisible();
    await library.getByText('Generative · Labs').scrollIntoViewIfNeeded();
    // The click on "All N models…" leaves the pointer over the example's "About this picture"
    // link at 1024 px wide; a baseline must not carry its hover.
    await page.mouse.move(0, 0);
    await shoot(page, 'library-kandinsky');
  });

  test('Recipes library with the list and a recipe', async ({ page }) => {
    await openApp(page, {
      ...ready,
      recipes: [
        { ...recipeFixture, id: 'a', name: 'Phone photos' },
        { ...recipeFixture, id: 'b', name: 'Old slides', output_scale: 2 },
        { ...recipeFixture, id: 'c', name: 'Web banners', output_scale: 2 },
      ],
      installed: [...(ready.installed ?? []), 'span_photo_x4'],
      settings: { ...ready.settings, recipe_pins: ['a'] },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Recipes', exact: true }).click();
    await page.getByRole('button', { name: 'Browse recipes…' }).click();
    await page.getByRole('dialog', { name: 'Recipes' }).locator('.row').first().click();
    await shoot(page, 'recipes-library');
  });

  test('Recipes library with a recipe saved with the old Faces step', async ({ page }) => {
    await openApp(page, {
      ...ready,
      recipes: [
        {
          ...recipeFixture,
          id: 'p',
          name: 'Portraits',
          fixes: ['noise', 'faces'],
          enable_face_model: true,
          face_fidelity: 70,
          stages: [
            { kind: 'restore', model_id: 'scunet_color_real_psnr', fix: 'noise' },
            { kind: 'upscale', model_id: 'span_photo_x4' },
            { kind: 'face_restore', model_id: 'a_face_model', fidelity: 0.7 },
          ],
        },
      ],
      installed: [...(ready.installed ?? []), 'span_photo_x4'],
      settings: { ...ready.settings, recipe_pins: ['p'] },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Recipes', exact: true }).click();
    await page.getByRole('button', { name: 'Browse recipes…' }).click();
    const sheet = page.getByRole('dialog', { name: 'Recipes' });
    await sheet.locator('.row').first().click();
    // The recipe runs without the old Faces step: nothing in its plan names it.
    await expect(sheet).toContainText('Portraits');
    await expect(sheet.getByText('Faces', { exact: true })).toHaveCount(0);
    await shoot(page, 'recipes-old-faces');
  });

  test('stored settings with the old Faces chip load without it', async ({ page }) => {
    await openApp(page, {
      ...ready,
      settings: {
        ...ready.settings,
        fixes: ['noise', 'faces'],
        enable_face_model: true,
        face_fidelity: 70,
      },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await expect(page.getByRole('checkbox', { name: 'Faces', exact: true })).toHaveCount(0);
    await expect(page.locator('.foot-plan')).not.toContainText('Faces');
    await shoot(page, 'panel-old-faces-settings');
  });

  test('Recipes library with a workflow card', async ({ page }) => {
    await openApp(page, ready);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Recipes', exact: true }).click();
    await page.getByRole('button', { name: 'Browse recipes…' }).click();
    const sheet = page.getByRole('dialog', { name: 'Recipes' });
    await sheet.locator('.row').filter({ hasText: 'Web image (JPEG)' }).click();
    await shoot(page, 'recipes-workflow-card');
  });
  test('Edit with twelve photos: the count on the cost line and the two buttons', async ({
    page,
  }) => {
    await openApp(page, editBatch);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page
      .getByLabel('What to change', { exact: true })
      .fill('Add natural colour to this black-and-white photo');
    await expect(page.locator('.foot-cost-time [aria-hidden]')).toHaveText(
      '28 min for 12 edits measured',
    );
    await page.mouse.move(0, 0);
    await shoot(page, 'edit-batch-ready');
  });

  test('Edit with twelve photos while the batch runs: the rows and the bar', async ({ page }) => {
    await page.clock.install();
    // Keep the running queue's timings and leave the separate Start estimate to the ready screenshot.
    await openApp(page, { ...editBatchRunning, editEstimate: null });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page
      .getByLabel('What to change', { exact: true })
      .fill('Add natural colour to this black-and-white photo');
    await page.getByRole('button', { name: 'Edit all 12' }).click();
    await expect(page.locator('.status-bar strong')).toContainText('Editing · 38% · 10 waiting');
    await showPane(page, 'media');
    await expect(page.locator('.media-list .queue-state').first()).toHaveText('Done · 2 min 5 s');
    await page.mouse.move(0, 0);
    await shoot(page, 'edit-batch-running');
  });

  test('Recipes library with an Edit recipe selected', async ({ page }) => {
    await openApp(page, editRecipes);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Recipes', exact: true }).click();
    await page.getByRole('button', { name: 'Browse recipes…' }).click();
    await page
      .getByRole('dialog', { name: 'Recipes' })
      .locator('.row')
      .filter({ hasText: 'Colourise prints' })
      .click();
    await shoot(page, 'recipes-library-edit');
  });

  test('Recipes menu in Edit with an Edit recipe applied', async ({ page }) => {
    await openApp(page, editRecipes);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('button', { name: 'Recipes', exact: true }).click();
    await page.getByRole('button', { name: /^Colourise prints/ }).click();
    await expect(page.getByLabel('What to change', { exact: true })).toHaveValue(
      /^Add natural colour/,
    );
    await page.mouse.move(0, 0);
    await page.getByRole('button', { name: 'Recipes', exact: true }).click();
    await expect(page.getByRole('button', { name: /^Colourise prints/ })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    await page.mouse.move(0, 0);
    // Wait for the debounced estimate before capturing the footer.
    await expect(page.locator('.foot-cost-time [aria-hidden]')).toHaveText('2 min measured');
    await shoot(page, 'recipes-menu-edit');
  });

  const stepsScenario = {
    ...ready,
    photos: 1,
    pairs: true,
    settings: {
      ...ready.settings,
      output_scale: 4,
      fix_stages: [
        { fix: 'jpeg', model_id: 'fbcnn_color' },
        { fix: 'colour', model_id: 'ddcolor_modelscope' },
        { fix: 'noise', model_id: 'scunet_color_real_gan' },
      ],
    },
  };
  const stepKinds = [
    { kind: 'restore', fix: 'jpeg', model_id: 'fbcnn_color' },
    { kind: 'restore', fix: 'colour', model_id: 'ddcolor_modelscope' },
    { kind: 'restore', fix: 'noise', model_id: 'scunet_color_real_gan' },
    { kind: 'upscale', model_id: 'span_photo_x4' },
  ];

  test('the viewer during step 2 of 4, with the plan line marked', async ({ page }) => {
    await openApp(page, {
      ...stepsScenario,
      running: true,
      jobSteps: stepKinds.map((step, index) => ({
        ...step,
        state: index === 0 ? 'done' : index === 1 ? 'running' : 'waiting',
      })),
    });
    await expect(page.locator('.status-bar strong')).toContainText('Step 2 of 4 · Colour');
    await showPane(page, 'preview');
    await expect(page.locator('.canvas-well .step-label')).toHaveText('Step 2 of 4 · Colour');
    await shoot(page, 'steps-running');
  });

  test('the step chips above a finished result', async ({ page }) => {
    await openApp(page, {
      ...stepsScenario,
      finished: true,
      outputs: { 1: [{ id: 'job-steps', label: 'SPAN ×4', quality: 'Quick', seconds: 40 }] },
      lastSteps: {
        job_id: 'job-steps',
        media_id: 'photo-1',
        steps: stepKinds.map((step, index) => ({ ...step, state: 'done', kept: index < 3 })),
      },
    });
    await showPane(page, 'preview');
    const chips = page.getByRole('group', { name: 'Result after each step' });
    await expect(chips.getByRole('button')).toHaveText(['JPEG', 'Colour', 'Noise', '4×']);
    await shoot(page, 'steps-chips');
  });
  const patchScenario = {
    ...ready,
    features: [...(ready.features ?? []), 'patch_preview'],
    installed: ['localsr_quick_x4_v1', 'denoise_realplksr_1x', 'scunet_color_real_psnr'],
    settings: {
      ...ready.settings,
      output_scale: 4,
      fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
      fixes: ['noise'],
    },
  };
  const openPatchButton = (page: Page) =>
    layoutFor(page.viewportSize()?.width ?? 1024, 100).compact
      ? page.getByRole('button', { name: 'Preview on photo', exact: true })
      : page.locator('.foot-preview-btn');
  const finishedPatch = async (page: Page) => {
    await page.getByRole('button', { name: 'Not now' }).click();
    await showPane(page, 'preview');
    await openPatchButton(page).click();
    await expect(page.getByRole('group', { name: 'Preview square controls' })).toBeVisible();
    await patchSettled(page);
    await page.mouse.move(0, 0);
  };
  const patchSettled = async (page: Page) => {
    await expect(page.locator('.patch-frame')).not.toHaveClass(/dashed/);
    await expect(page.getByRole('status', { name: 'Previewing' })).toHaveCount(0);
  };

  test('the preview patch with its pill, finished', async ({ page }) => {
    await openApp(page, patchScenario);
    await finishedPatch(page);
    await shoot(page, 'patch-ready');
  });

  test('the preview patch after a job with a result: the head keeps the file and the button', async ({
    page,
  }) => {
    await openApp(page, {
      ...stepsScenario,
      installed: ['localsr_quick_x4_v1', 'fbcnn_color', 'ddcolor_modelscope', 'span_photo_x4'],
      features: [...(ready.features ?? []), 'patch_preview'],
      finished: true,
      outputs: { 1: [{ id: 'job-steps', label: 'SPAN ×4', quality: 'Quick', seconds: 40 }] },
      lastSteps: {
        job_id: 'job-steps',
        media_id: 'photo-1',
        steps: stepKinds.map((step, index) => ({ ...step, state: 'done', kept: index < 3 })),
      },
    });
    await page.getByRole('button', { name: 'Not now' }).click();
    await showPane(page, 'preview');
    await expect(page.getByRole('group', { name: 'Result after each step' })).toBeVisible();
    if (layoutFor(page.viewportSize()?.width ?? 1024, 100).compact) {
      await openPatchButton(page).click();
    } else {
      // Wide layout moves Preview into More while a finished result is shown (B-6).
      await page.getByRole('button', { name: 'More actions' }).click();
      await page.getByRole('menuitem', { name: /^Preview\b/ }).click();
    }
    await expect(page.getByTestId('patch-frame').locator('img')).toHaveCount(1);
    await expect(page.getByRole('group', { name: 'Result after each step' })).toHaveCount(0);
    await page.mouse.move(0, 0);
    await shoot(page, 'patch-after-job');
  });

  test('the preview patch waiting for a click', async ({ page }) => {
    await openApp(page, {
      ...patchScenario,
      settings: { ...patchScenario.settings, preview_patch: 'manual' },
    });
    await page.getByRole('button', { name: 'Not now' }).click();
    await showPane(page, 'preview');
    await openPatchButton(page).click();
    await patchSettled(page);
    await showPane(page, 'enhance');
    await page.getByRole('checkbox', { name: 'Blur', exact: true }).check();
    await showPane(page, 'preview');
    await expect(
      page
        .getByRole('group', { name: 'Preview update' })
        .getByRole('button', { name: /^Update preview/ }),
    ).toBeVisible();
    await page.mouse.move(0, 0);
    await shoot(page, 'patch-update');
  });

  test('the preview patch comparing two models', async ({ page }) => {
    await openApp(page, patchScenario);
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page
      .getByRole('checkbox', { name: 'Noise', exact: true })
      .locator('../..')
      .locator('.fix-value')
      .click();
    await page
      .getByRole('group', { name: 'Noise options' })
      .getByRole('button', { name: /^(All \d+ models|Open in library)…$/ })
      .click();
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library.getByRole('button', { name: /^SCUNet Color/ }).click();
    await library.getByRole('button', { name: 'Try on this photo' }).click();
    await expect(library).toHaveCount(0);
    await showPane(page, 'preview');
    await expect(page.getByRole('radiogroup', { name: 'Compare models' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Use B' })).toBeEnabled();
    await patchSettled(page);
    await page.mouse.move(0, 0);
    await shoot(page, 'patch-two-models');
  });

  test('the preview patch with Remove objects finished', async ({ page }) => {
    await openApp(page, {
      ...patchScenario,
      features: [
        ...(patchScenario.features ?? []),
        'image_remove_objects',
        'image_remove_objects_model',
        'stage_params_and_masks',
        'patch_remove',
      ],
      installed: [...patchScenario.installed, 'migan'],
      removeMarks: { 1: [{ mode: 'paint', size: 60, points: [400, 400, 500, 450] }] },
      settings: {
        ...patchScenario.settings,
        step_stages: [{ step: 'remove', params: { remove_method: 'classic' } }],
      },
    });
    await finishedPatch(page);
    await expect(page.getByTestId('patch-frame').locator('img')).toHaveCount(1);
    await page.mouse.move(0, 0);
    await shoot(page, 'patch-remove');
  });

  test('the preview patch comparing a suggestion', async ({ page }) => {
    await openApp(page, {
      ...patchScenario,
      features: [...patchScenario.features, 'diagnosis', 'fix_strength', 'stage_params_and_masks'],
      installed: ['localsr_quick_x4_v1', 'nafnet_sidd_width64'],
      settings: { ...ready.settings, quality: 'best', output_scale: 4, suggestions: true },
      suggestions: { download: 464_000_000 },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('button', { name: 'Suggest', exact: true }).click();
    await page
      .getByRole('group', { name: 'Custom recipe' })
      .getByRole('button', { name: 'Preview', exact: true })
      .click();
    await showPane(page, 'preview');
    await expect(page.getByRole('group', { name: 'Preview square controls' })).toBeVisible();
    await expect(page.getByRole('group', { name: 'Compare plans' })).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Use B' })).toHaveCount(0);
    await patchSettled(page);
    await page.mouse.move(0, 0);
    await shoot(page, 'patch-suggestion');
  });

  test('the preview patch comparing a suggestion with a missing model', async ({ page }) => {
    await openApp(page, {
      ...patchScenario,
      features: [...patchScenario.features, 'diagnosis', 'fix_strength', 'stage_params_and_masks'],
      installed: ['localsr_quick_x4_v1'],
      settings: { ...ready.settings, quality: 'best', output_scale: 4, suggestions: true },
      suggestions: { download: 464_000_000 },
    });
    await showPane(page, 'enhance');
    await page.getByRole('button', { name: 'Not now' }).click();
    await page.getByRole('button', { name: 'Suggest', exact: true }).click();
    await page
      .getByRole('group', { name: 'Custom recipe' })
      .getByRole('button', { name: 'Preview', exact: true })
      .click();
    await showPane(page, 'preview');
    await expect(page.getByRole('group', { name: 'Preview square controls' })).toBeVisible();
    await expect(page.getByRole('group', { name: 'Compare plans' })).toHaveCount(0);
    await expect(page.getByRole('group', { name: 'Model download' })).toHaveCount(0);
    await expect(page.locator('.patch-status-pill[role="status"]')).toContainText(
      'is not downloaded.',
    );
    await expect(page.locator('.foot-preview-btn')).toHaveText(/^Download .+, then preview$/);
    await expect(page.getByRole('status', { name: 'Previewing' })).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Use B' })).toHaveCount(0);
    await page.mouse.move(0, 0);
    await shoot(page, 'patch-suggestion-incomplete');
  });
});
