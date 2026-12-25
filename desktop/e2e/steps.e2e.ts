import { expect, test, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import { emit, hostCalls } from './fake-host';
import { areas, dusty, lettered, objects, ready } from './fixtures';

// A four-step photo job (JPEG, Colour, Noise, 4x) as the engine reports it, against the fake host.
// Between the steps the viewer keeps the sharpest picture it has; after the job the chips show
// what each step made.

const JOB = 'job-photo-1';
const STEPS = [
  { kind: 'restore', fix: 'jpeg', model_id: 'fbcnn_color' },
  { kind: 'restore', fix: 'colour', model_id: 'ddcolor_modelscope' },
  { kind: 'restore', fix: 'noise', model_id: 'scunet_color_real_gan' },
  { kind: 'upscale', fix: '', model_id: 'span_photo_x4' },
] as const;
const NAMES = ['JPEG', 'Colour', 'Noise', 'Upscale 4×'];

const scenario = (withPictures = true) => ({
  ...ready,
  photos: 1,
  running: true,
  pairs: true,
  features: [...(ready.features ?? []), ...(withPictures ? ['stage_results'] : [])],
  settings: {
    ...ready.settings,
    output_scale: 4,
    fix_stages: STEPS.filter((step) => step.fix).map((step) => ({
      fix: step.fix,
      model_id: step.model_id,
    })),
  },
  jobSteps: STEPS.map((step, index) => ({
    ...step,
    state: index === 0 ? ('running' as const) : ('waiting' as const),
  })),
});

/** A 2048 px wide step picture; the hue tells the steps apart. */
const stepPicture = (hue: number) =>
  'data:image/svg+xml;utf8,' +
  encodeURIComponent(
    `<svg xmlns="http://www.w3.org/2000/svg" width="2048" height="1365" viewBox="0 0 16 11">` +
      `<rect width="16" height="11" fill="hsl(${hue},60%,55%)"/>` +
      `<circle cx="8" cy="5" r="3" fill="hsl(${hue + 40},70%,80%)"/></svg>`,
  );

const startStep = (page: Page, index: number) =>
  emit(page, 'worker-message', {
    type: 'stage_started',
    data: {
      job_id: JOB,
      stage_index: index,
      stage_count: STEPS.length,
      step: STEPS[index].kind,
      fix: STEPS[index].fix,
    },
  });

async function finishStep(
  page: Page,
  index: number,
  extra: { picture?: boolean; skipped?: boolean; note?: string; kept?: boolean } = {},
) {
  const { picture = true, skipped = false, note = '', kept = true } = extra;
  await emit(page, 'worker-message', {
    type: 'stage_result',
    data: {
      job_id: JOB,
      stage_index: index,
      stage_count: STEPS.length,
      step: STEPS[index].kind,
      fix: STEPS[index].fix,
      skipped,
      note,
      ...(picture && !skipped ? { preview_url: stepPicture(20 + index * 70) } : {}),
      image_path: kept && !skipped ? `/fixture/steps/${JOB}/${index}.png` : '',
    },
  });
  await emit(page, 'worker-message', {
    type: 'stage_completed',
    data: { job_id: JOB, stage_index: index, stage_count: STEPS.length },
  });
}

/** The 320 px picture the engine sends as a full-image tile at the start of a step. */
async function sendSmallFullImageTile(page: Page, index: number) {
  const jpeg = await page.evaluate(() => {
    const canvas = document.createElement('canvas');
    canvas.width = 320;
    canvas.height = 213;
    const ctx = canvas.getContext('2d')!;
    ctx.fillStyle = 'rgb(200, 30, 30)';
    ctx.fillRect(0, 0, 320, 213);
    return canvas.toDataURL('image/jpeg', 0.9).split(',')[1];
  });
  await emit(page, 'worker-message', {
    type: 'live_preview_frame',
    data: {
      job_id: JOB,
      sequence: 10 + index,
      stage_index: index,
      preview_kind: 'tile',
      output_x: 0,
      output_y: 0,
      output_width: 320,
      output_height: 213,
      image_width: 320,
      image_height: 213,
      jpeg_base64: jpeg,
    },
  });
}

/** Records the narrowest decoded picture the viewer's base had since this call, frame by frame. */
const watchBase = (page: Page) =>
  page.evaluate(() => {
    const w = window as unknown as { __base?: { min: number; srcs: string[] } };
    w.__base = { min: Infinity, srcs: [] };
    const tick = () => {
      const img = document.querySelector('.source-image') as HTMLImageElement | null;
      if (img && img.complete && img.naturalWidth > 0 && w.__base) {
        w.__base.min = Math.min(w.__base.min, img.naturalWidth);
        if (w.__base.srcs.at(-1) !== img.currentSrc) w.__base.srcs.push(img.currentSrc);
      }
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });
const baseReport = (page: Page) =>
  page.evaluate(() => (window as unknown as { __base: { min: number; srcs: string[] } }).__base);

const sourceSrc = (page: Page) =>
  page.locator('.source-image').evaluate((img) => (img as HTMLImageElement).currentSrc);
const baseWidth = (page: Page) =>
  page.locator('.source-image').evaluate((img) => (img as HTMLImageElement).naturalWidth);
const statusTitle = (page: Page) => page.locator('.status-bar .status-copy strong');
const stepLabelOf = (page: Page) => page.locator('.canvas-well .step-label');
const planLine = (page: Page) => page.locator('.foot-plan');

test.describe('steps of a job', () => {
  test('a four-step run with step pictures: sharp base, label, plan marks, M, chips', async ({
    page,
  }) => {
    await openApp(page, scenario());
    await showPane(page, 'preview');
    const original = await sourceSrc(page);
    expect(await baseWidth(page)).toBeGreaterThanOrEqual(1000);
    await watchBase(page);

    await startStep(page, 0);
    await expect(stepLabelOf(page)).toHaveText('Step 1 of 4 · JPEG');
    await expect(statusTitle(page)).toContainText('Step 1 of 4 · JPEG');
    await expect(planLine(page)).toHaveAccessibleDescription(
      'Plan: JPEG running, Colour, Noise, Upscale 4×',
    );

    // A small full-image picture of step 2 never replaces the sharp source.
    await sendSmallFullImageTile(page, 0);
    await page.waitForTimeout(300);
    expect(await sourceSrc(page)).toBe(original);

    await finishStep(page, 0);
    await startStep(page, 1);
    await expect(stepLabelOf(page)).toHaveText('Step 2 of 4 · Colour');
    await expect(statusTitle(page)).toContainText('Step 2 of 4 · Colour');
    await expect(planLine(page)).toHaveAccessibleDescription(
      'Plan: JPEG done, Colour running, Noise, Upscale 4×',
    );
    // The base is now the picture of step 1, 2048 px wide.
    await expect.poll(() => baseWidth(page)).toBe(2048);
    const afterJpeg = await sourceSrc(page);
    expect(afterJpeg).not.toBe(original);

    // Colour has no tiles; a small picture still changes nothing.
    await sendSmallFullImageTile(page, 1);
    await page.waitForTimeout(300);
    expect(await sourceSrc(page)).toBe(afterJpeg);

    // Hold M: the original, without the label; release: back to the step picture.
    await page.locator('.canvas-well').hover();
    await page.keyboard.down('m');
    await expect.poll(() => sourceSrc(page)).toBe(original);
    await expect(stepLabelOf(page)).toHaveCount(0);
    await page.keyboard.up('m');
    await expect.poll(() => sourceSrc(page)).toBe(afterJpeg);
    await expect(stepLabelOf(page)).toHaveText('Step 2 of 4 · Colour');

    await finishStep(page, 1);
    await startStep(page, 2);
    await expect(stepLabelOf(page)).toHaveText('Step 3 of 4 · Noise');
    await finishStep(page, 2);
    await startStep(page, 3);
    await expect(stepLabelOf(page)).toHaveText('Step 4 of 4 · Upscale 4×');
    await expect(statusTitle(page)).toContainText('Step 4 of 4 · Upscale 4×');
    await expect(planLine(page)).toHaveAccessibleDescription(
      'Plan: JPEG done, Colour done, Noise done, Upscale 4× running',
    );

    // The base never was smaller than 1000 px at any frame of the run.
    const report = await baseReport(page);
    expect(report.min).toBeGreaterThanOrEqual(1000);

    await emit(page, 'worker-message', {
      type: 'job_completed',
      data: { job_id: JOB, output_path: `/fixture/results/${JOB}.png` },
    });
    await expect(stepLabelOf(page)).toHaveCount(0);

    const chips = page.getByRole('group', { name: 'Result after each step' });
    await expect(chips).toBeVisible();
    await expect(chips.getByRole('button')).toHaveText(['JPEG', 'Colour', 'Noise', '4×']);
    await expect(chips.getByRole('button', { name: '4×' })).toHaveAttribute('aria-pressed', 'true');

    // Noise changes the result side to that step's picture.
    await chips.getByRole('button', { name: 'Noise' }).click();
    await expect(chips.getByRole('button', { name: 'Noise' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    await expect(chips.getByRole('button', { name: '4×' })).toHaveAttribute(
      'aria-pressed',
      'false',
    );
    await expect
      .poll(async () =>
        (await hostCalls(page, 'request_image_comparison')).map(
          (call) => (call.args as { showing?: string }).showing,
        ),
      )
      .toContain(`${JOB}#2`);
    await expect(page.getByText('After Noise').first()).toBeVisible();

    // Against the original: the switch still compares the chosen step with it.
    const views = page.getByRole('radiogroup', { name: 'Comparison view' });
    await expect(views.getByRole('radio')).toHaveText(['Original', 'Split', 'Result']);
    await views.getByRole('radio', { name: 'Split' }).click();
    await expect(page.getByRole('slider', { name: 'Before and after comparison' })).toBeVisible();
    await expect(chips.getByRole('button', { name: 'Noise' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
  });

  test('a skipped step keeps the picture, says so for a moment and stays a disabled chip', async ({
    page,
  }) => {
    await openApp(page, scenario());
    await showPane(page, 'preview');
    const original = await sourceSrc(page);
    const note = 'The picture shows no JPEG blocks.';

    await startStep(page, 0);
    await finishStep(page, 0, { skipped: true, note });
    await expect(stepLabelOf(page)).toHaveText('Step 1 of 4 · JPEG skipped');
    expect(await sourceSrc(page)).toBe(original);
    await expect(planLine(page)).toHaveAccessibleDescription(
      'Plan: JPEG skipped, Colour, Noise, Upscale 4×',
    );

    await startStep(page, 1);
    await finishStep(page, 1);
    await startStep(page, 2);
    await finishStep(page, 2);
    await startStep(page, 3);
    await emit(page, 'worker-message', {
      type: 'job_completed',
      data: { job_id: JOB, output_path: `/fixture/results/${JOB}.png` },
    });

    const chips = page.getByRole('group', { name: 'Result after each step' });
    const jpeg = chips.getByRole('button', { name: 'JPEG' });
    await expect(jpeg).toBeDisabled();
    await expect(jpeg).toHaveAttribute('title', note);
    await expect(chips.getByRole('button', { name: 'Colour' })).toBeEnabled();
  });

  test('an older engine sends no step pictures: the source stays the base, no error', async ({
    page,
  }) => {
    const errors: string[] = [];
    page.on('pageerror', (error) => errors.push(String(error)));
    await openApp(page, scenario(false));
    await showPane(page, 'preview');
    const original = await sourceSrc(page);
    await watchBase(page);

    for (let index = 0; index < STEPS.length; index += 1) {
      await startStep(page, index);
      await expect(stepLabelOf(page)).toHaveText(`Step ${index + 1} of 4 · ${NAMES[index]}`);
      if (index < 3) {
        await sendSmallFullImageTile(page, index);
        await page.waitForTimeout(250);
        expect(await sourceSrc(page)).toBe(original);
        await emit(page, 'worker-message', {
          type: 'stage_completed',
          data: { job_id: JOB, stage_index: index, stage_count: STEPS.length },
        });
      }
    }
    expect(await sourceSrc(page)).toBe(original);
    expect((await baseReport(page)).min).toBeGreaterThanOrEqual(1000);
    expect(errors).toEqual([]);
  });
});

test('painting an object and pressing Done shows 1 area and Remove objects in the plan line', async ({
  page,
}) => {
  await openApp(page, objects);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  const fixes = page.getByRole('group', { name: 'Clean up', exact: true });
  const row = fixes.getByRole('checkbox', { name: 'Remove objects', exact: true });
  await row.check();
  const bar = page.getByRole('toolbar', { name: 'Remove objects' });
  await expect(bar).toBeVisible();
  await expect(bar.getByRole('combobox', { name: 'How the place is filled' })).toHaveValue('auto');
  // Without paint the plan does not list the step.
  await expect(page.locator('.foot-plan')).not.toHaveAttribute('title', /Remove objects/);
  const well = page.locator('.canvas-well');
  const box = (await well.boundingBox())!;
  await page.mouse.move(box.x + box.width * 0.4, box.y + box.height * 0.5);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width * 0.5, box.y + box.height * 0.55, { steps: 6 });
  await page.mouse.up();
  await bar.getByRole('button', { name: 'Done' }).click();
  await expect(bar).toHaveCount(0);
  // Below 1280 px the panes are pages: painting is in the viewer, the rows are on Enhance.
  await showPane(page, 'enhance');
  const value = row.locator('../..').locator('.fix-value');
  await expect(value).toHaveText('1 area');
  await expect(page.locator('.foot-plan')).toHaveAttribute('title', /Remove objects/);
  // The strokes went to the host under the step's own id, and Dust & scratches kept none.
  const saved = (await hostCalls(page, 'set_step_strokes')).map(
    (call) => (call.args as { step: string }).step,
  );
  expect(saved).toContain('remove');
  expect(saved).not.toContain('repair');
});

test('Preview ends painting and opens the square on the paint with Remove objects picked', async ({
  page,
}) => {
  await openApp(page, objects);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  const fixes = page.getByRole('group', { name: 'Clean up', exact: true });
  await fixes.getByRole('checkbox', { name: 'Remove objects', exact: true }).check();
  const bar = page.getByRole('toolbar', { name: 'Remove objects' });
  await expect(bar).toBeVisible();
  const preview = bar.getByRole('button', { name: 'Preview', exact: true });
  await expect(preview).toBeDisabled();
  await expect(preview).toHaveAttribute('title', 'Paint over something first.');

  // Paint near the upper-left of the photo so the placed square sits off-centre.
  const well = page.locator('.canvas-well');
  const box = (await well.boundingBox())!;
  await page.mouse.move(box.x + box.width * 0.25, box.y + box.height * 0.25);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width * 0.3, box.y + box.height * 0.3, { steps: 6 });
  await page.mouse.up();
  await expect(preview).toBeEnabled();
  await expect(preview).toHaveAttribute('title', 'Ends painting and shows the fill on the photo');

  await preview.click();
  await expect(bar).toHaveCount(0);
  const controls = page.getByRole('group', { name: 'Preview square controls' });
  await expect(controls).toBeVisible();
  await expect(
    controls.getByRole('button', { name: 'Drag handle to move preview square' }),
  ).toBeFocused();
  await expect(
    controls
      .getByRole('radiogroup', { name: 'Toggle enhanced preview' })
      .getByRole('radio', { name: 'Result' }),
  ).toHaveAttribute('aria-checked', 'true');
  await expect(page.getByTestId('patch-frame').locator('img')).toHaveCount(1);
  const saved = (await hostCalls(page, 'set_step_strokes')).map(
    (call) => (call.args as { step: string }).step,
  );
  expect(saved).toContain('remove');
  const patchCalls = await hostCalls(page, 'request_patch_preview');
  expect(patchCalls.length).toBeGreaterThan(0);
  const lastPatch = patchCalls.at(-1)!.args as {
    region: { x: number; y: number };
    input: { step_stages?: { step: string }[] };
  };
  expect(lastPatch.input.step_stages?.map((stage) => stage.step)).toContain('remove');
  expect(lastPatch.region.x).toBeLessThan(500);
  expect(lastPatch.region.y).toBeLessThan(350);
});

test('the bar keeps ? and Done together and inside the viewer at 1024', async ({ page }) => {
  await openApp(page, objects);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  const fixes = page.getByRole('group', { name: 'Clean up', exact: true });
  await fixes.getByRole('checkbox', { name: 'Remove objects', exact: true }).check();
  const bar = page.getByRole('toolbar', { name: 'Remove objects' });
  await expect(bar).toBeVisible();
  const viewerBox = (await page.locator('.preview-pane').boundingBox())!;
  const barBox = (await bar.boundingBox())!;
  const helpBox = (await bar.getByRole('button', { name: 'About Remove objects' }).boundingBox())!;
  const doneBox = (await bar.getByRole('button', { name: 'Done' }).boundingBox())!;
  const previewBox = (await bar.getByRole('button', { name: 'Preview' }).boundingBox())!;
  expect(barBox.x).toBeGreaterThanOrEqual(viewerBox.x);
  expect(barBox.x + barBox.width).toBeLessThanOrEqual(viewerBox.x + viewerBox.width + 0.5);
  expect(Math.abs(helpBox.y - doneBox.y)).toBeLessThanOrEqual(4);
  if (viewerBox.width >= 560) {
    expect(helpBox.y - barBox.y).toBeLessThan(20);
    expect(previewBox.x).toBeLessThan(helpBox.x);
  } else {
    expect(barBox.height).toBeLessThan(84);
  }
  expect(helpBox.x).toBeLessThan(doneBox.x);
});

test('painting an area for Noise shows Painted in its popover', async ({ page }) => {
  await openApp(page, areas);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await page.getByRole('checkbox', { name: 'Noise', exact: true }).check();
  const value = page.locator('.fix-row[data-step="noise"] .fix-value');
  await value.click();
  const pop = page.getByRole('group', { name: 'Noise options' });
  await expect(pop.getByText('Whole photo', { exact: true })).toBeVisible();
  await pop.getByRole('button', { name: 'Paint…' }).click();
  const bar = page.getByRole('toolbar', { name: 'Noise: area' });
  await expect(bar).toBeVisible();
  const box = (await page.locator('.canvas-well').boundingBox())!;
  await page.mouse.move(box.x + box.width * 0.3, box.y + box.height * 0.4);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width * 0.6, box.y + box.height * 0.45, { steps: 6 });
  await page.mouse.up();
  await bar.getByRole('button', { name: 'Done' }).click();
  await expect(bar).toHaveCount(0);
  await showPane(page, 'enhance');
  await expect(value.locator('.area-mark')).toHaveCount(1);
  await value.click();
  await expect(pop).toContainText('Painted');
  const saved = (await hostCalls(page, 'set_step_strokes')).map(
    (call) => (call.args as { step: string }).step,
  );
  expect(saved).toEqual(['noise']);
  await pop.getByRole('button', { name: 'Whole photo' }).click();
  // The popover stays open and its line reads the new state.
  await expect(pop).toContainText('Whole photo');
  await expect(value.locator('.area-mark')).toHaveCount(0);
});

const trigger = (page: Page) =>
  page
    .getByRole('toolbar', { name: 'Dust & scratches' })
    .getByRole('button', { name: /^(Find…|\d+ marks?|Looking…)/ });

async function dustBar(page: Page, scenario: Parameters<typeof openApp>[1] = dusty) {
  await openApp(page, scenario);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await page.getByRole('checkbox', { name: 'Dust & scratches', exact: true }).check();
  const value = page.locator('.fix-value[data-paints="repair"]');
  await expect(value).toHaveText('3 marks');
  await value.click();
  const bar = page.getByRole('toolbar', { name: 'Dust & scratches' });
  await expect(bar).toBeVisible();
  return { bar, value };
}

test('Find marks: after a search the Dust & scratches row reads 315 marks', async ({ page }) => {
  const { bar } = await dustBar(page);
  await expect(trigger(page)).toHaveText('3 marks');
  await trigger(page).click();
  await page.getByRole('button', { name: 'Find marks', exact: true }).click();
  await expect(trigger(page)).toHaveText('315 marks');
  await expect(page.getByText('312 found · 3 painted by you')).toBeVisible();
  const calls = (await hostCalls(page, 'find_marks')).map((call) => call.args);
  expect(calls).toEqual([{ mediaId: 'photo-1', sensitivity: 0.35 }]);
  await page.keyboard.press('Escape');
  await expect(bar).toBeVisible();
  await page.getByRole('button', { name: 'Done' }).click();
  await showPane(page, 'enhance');
  await expect(page.locator('.fix-value[data-paints="repair"]')).toHaveText('315 marks');
});

test('Find marks: Thorough then Find again sends 0.6, and many warns', async ({ page }) => {
  await dustBar(page, { ...dusty, dust: { count: 900, many: true } });
  await trigger(page).click();
  await page.getByRole('radio', { name: 'Thorough' }).click();
  await page.getByRole('button', { name: 'Find marks', exact: true }).click();
  await expect(page.getByText('Many marks. Check them first.')).toBeVisible();
  await expect(trigger(page)).toHaveText('903 marks, many');
  await page.getByRole('button', { name: 'Find again' }).click();
  await expect
    .poll(async () =>
      (await hostCalls(page, 'find_marks')).map(
        (c) => (c.args as { sensitivity: number }).sensitivity,
      ),
    )
    .toEqual([0.6, 0.6]);
  await page.getByRole('button', { name: 'Clear found marks' }).click();
  await expect(trigger(page)).toHaveText('3 marks');
});

test('Find marks: the popover is inside the window and the bar keeps ? and Done on its first row', async ({
  page,
}) => {
  await dustBar(page, { ...dusty, dust: { count: 312, delayMs: 800 } });
  await trigger(page).click();
  const pop = (await page.locator('.pop').boundingBox())!;
  const view = page.viewportSize()!;
  expect(pop.x).toBeGreaterThanOrEqual(0);
  expect(pop.y).toBeGreaterThanOrEqual(0);
  expect(pop.x + pop.width).toBeLessThanOrEqual(view.width);
  expect(pop.y + pop.height).toBeLessThanOrEqual(view.height);
  await page.keyboard.press('Escape');
  const viewerBox = (await page.locator('.preview-pane').boundingBox())!;
  const bar = page.getByRole('toolbar', { name: 'Dust & scratches' });
  const box = (await bar.boundingBox())!;
  const done = (await bar.getByRole('button', { name: 'Done' }).boundingBox())!;
  const help = (await bar.getByRole('button', { name: 'About Dust & scratches' }).boundingBox())!;
  expect(Math.abs(help.y - done.y)).toBeLessThanOrEqual(4);
  if (viewerBox.width >= 560) {
    expect(done.y).toBeLessThan(box.y + 40);
    expect(help.y).toBeLessThan(box.y + 40);
  } else {
    expect(box.height).toBeLessThan(84);
  }
  expect(box.x).toBeGreaterThanOrEqual(viewerBox.x);
  expect(box.x + box.width).toBeLessThanOrEqual(viewerBox.x + viewerBox.width + 0.5);
});

test('Find marks: an erase stroke takes a found mark off at once, and the halo stays', async ({
  page,
}) => {
  const { bar } = await dustBar(page);
  await trigger(page).click();
  await page.getByRole('button', { name: 'Find marks', exact: true }).click();
  await expect(page.locator('.found-tint')).toHaveCount(1);
  await page.keyboard.press('Escape');
  await expect(page.locator('mask.found-mask path')).toHaveCount(0);
  await expect(page.locator('.found-halo-dark')).toHaveCount(1);
  await expect(page.locator('.found-halo-light')).toHaveCount(1);
  const stage = (await page.locator('.image-stage').boundingBox())!;
  await page.keyboard.press('e');
  await page.mouse.move(stage.x + stage.width * 0.55, stage.y + stage.height * 0.1);
  await page.mouse.down();
  await page.mouse.move(stage.x + stage.width * 0.7, stage.y + stage.height * 0.1, { steps: 6 });
  await page.mouse.up();
  await expect(page.locator('mask.found-mask path')).toHaveCount(1);
  // M hides both layers while it is held.
  await page.keyboard.down('m');
  await expect(page.locator('svg.mask-paint')).toHaveClass(/hidden/);
  await page.keyboard.up('m');
  await expect(page.locator('svg.mask-paint')).not.toHaveClass(/hidden/);
  const zoom = page.getByRole('group', { name: 'Preview zoom' });
  await page.getByRole('button', { name: 'Zoom in' }).click();
  await expect(page.locator('.found-halo-dark')).toHaveCount(1);
  await expect(zoom).not.toContainText(/^\s*[−-]?\s*100%/);
  await expect(bar).toBeVisible();
});

test('Text: Check… shows outlines, Not text paints hatch -> Edited, M hides both, and bar wraps cleanly', async ({
  page,
}) => {
  await openApp(page, {
    ...lettered,
    settings: { ...lettered.settings, step_stages: [{ step: 'text' }] },
  });
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await expect(page.locator('.fix-value[data-paints="text"]')).toHaveText('Check…');
  await page.locator('.fix-value[data-paints="text"]').click();

  const bar = page.getByRole('toolbar', { name: 'Text' });
  await expect(bar).toBeVisible();
  await expect(bar.getByRole('button', { name: /2 lines/ })).toBeVisible();
  await expect(page.locator('.text-outlines .text-line-outline')).toHaveCount(2);

  // The bar stays inside the viewer; single-row at >= 560 px viewer, clean two-row wrap below.
  const viewerBox = (await page.locator('.preview-pane').boundingBox())!;
  const box = (await bar.boundingBox())!;
  const done = (await bar.getByRole('button', { name: 'Done' }).boundingBox())!;
  const help = (await bar.getByRole('button', { name: 'About Text' }).boundingBox())!;
  expect(Math.abs(help.y - done.y)).toBeLessThanOrEqual(4);
  if (viewerBox.width >= 560) {
    expect(done.y).toBeLessThan(box.y + 40);
    expect(help.y).toBeLessThan(box.y + 40);
  } else {
    expect(box.height).toBeLessThan(84);
  }
  expect(box.x).toBeGreaterThanOrEqual(viewerBox.x);
  expect(box.x + box.width).toBeLessThanOrEqual(viewerBox.x + viewerBox.width + 0.5);

  // Paint Not text over a region, verify M hides layers, then Done updates row to Edited.
  const stage = (await page.locator('.image-stage').boundingBox())!;
  await bar.getByRole('radio', { name: 'Not text' }).click();
  await page.mouse.move(stage.x + stage.width * 0.25, stage.y + stage.height * 0.35);
  await page.mouse.down();
  await page.mouse.move(stage.x + stage.width * 0.55, stage.y + stage.height * 0.35, { steps: 6 });
  await page.mouse.up();
  await expect(page.locator('.mask-paint .exclude-tint')).toBeVisible();

  await page.keyboard.down('m');
  await expect(page.locator('svg.mask-paint')).toHaveClass(/hidden/);
  await page.keyboard.up('m');
  await expect(page.locator('svg.mask-paint')).not.toHaveClass(/hidden/);

  await bar.getByRole('button', { name: 'Done' }).click();
  await showPane(page, 'enhance');
  await expect(page.locator('.fix-value[data-paints="text"]')).toHaveText('Edited');
});

test('Text: sensitivity stops rerun detection within viewport bounds and keep strokes', async ({
  page,
}) => {
  await openApp(page, {
    ...lettered,
    textDetect: {
      bySensitivity: {
        0.25: [[120, 140, 560, 140, 560, 185, 120, 185]],
        0.5: [
          [120, 140, 560, 140, 560, 185, 120, 185],
          [140, 260, 480, 260, 480, 305, 140, 305],
        ],
        0.75: [
          [120, 140, 560, 140, 560, 185, 120, 185],
          [140, 260, 480, 260, 480, 305, 140, 305],
          [160, 340, 460, 340, 460, 380, 160, 380],
        ],
      },
    },
    settings: { ...lettered.settings, step_stages: [{ step: 'text' }] },
  });
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await page.locator('.fix-value[data-paints="text"]').click();
  const bar = page.getByRole('toolbar', { name: 'Text' });
  await expect(bar.getByRole('button', { name: /2 lines/ })).toBeVisible();

  // Paint one Text stroke so we can check it stays across stop switches.
  const stage = (await page.locator('.image-stage').boundingBox())!;
  await page.mouse.move(stage.x + stage.width * 0.25, stage.y + stage.height * 0.2);
  await page.mouse.down();
  await page.mouse.move(stage.x + stage.width * 0.45, stage.y + stage.height * 0.2, { steps: 4 });
  await page.mouse.up();
  await expect(page.locator('.mask-paint .mask-tint')).toBeVisible();

  await bar.getByRole('button', { name: /2 lines/ }).click();
  const pop = (await page.locator('.pop').boundingBox())!;
  const view = page.viewportSize()!;
  expect(pop.x).toBeGreaterThanOrEqual(0);
  expect(pop.y).toBeGreaterThanOrEqual(0);
  expect(pop.x + pop.width).toBeLessThanOrEqual(view.width);
  expect(pop.y + pop.height).toBeLessThanOrEqual(view.height);

  // The toolbar stays on one row at >= 560 px viewer (or wraps cleanly to two rows below),
  // the slider is custom-styled, and the Find text popover stays clear of found text outlines.
  const viewerWidth = (await page.locator('.preview-pane').boundingBox())!.width;
  const barBox = (await bar.boundingBox())!;
  expect(barBox.height).toBeLessThan(viewerWidth >= 560 ? 48 : 84);
  const sliderAppearance = await bar
    .locator('.paint-size input[type="range"]')
    .evaluate((el) => getComputedStyle(el).webkitAppearance);
  expect(sliderAppearance).toBe('none');
  const outlines = await page
    .locator('.text-outlines .text-line-outline')
    .evaluateAll((els) => els.map((el) => el.getBoundingClientRect().toJSON()));
  for (const box of outlines) {
    const overlaps =
      pop.x < box.right &&
      pop.x + pop.width > box.left &&
      pop.y < box.bottom &&
      pop.y + pop.height > box.top;
    expect(overlaps).toBe(false);
  }

  await page.getByRole('radio', { name: 'Thorough' }).click();
  await expect(bar.getByRole('button', { name: /3 lines/ })).toBeVisible();
  await expect(page.locator('.text-outlines .text-line-outline')).toHaveCount(3);
  await expect(page.locator('.mask-paint .mask-tint')).toBeVisible();

  expect(
    (await hostCalls(page, 'text_detect')).map(
      (c) => (c.args as { sensitivity: number }).sensitivity,
    ),
  ).toEqual([0.5, 0.75]);
});

test('Text: failed search offers Try again and queue refusal shows host text', async ({ page }) => {
  await openApp(page, {
    ...lettered,
    textDetect: { fail: 'The text detector could not be installed.' },
    settings: { ...lettered.settings, step_stages: [{ step: 'text' }] },
  });
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await page.locator('.fix-value[data-paints="text"]').click();
  const bar = page.getByRole('toolbar', { name: 'Text' });
  const status = bar.getByRole('status');
  await expect(status).toContainText('Could not search for text.');
  const tryAgain = status.getByRole('button', { name: 'Try again' });
  await expect(tryAgain).toBeVisible();
  const viewerWidth = (await page.locator('.preview-pane').boundingBox())!.width;
  expect((await bar.boundingBox())!.height).toBeLessThan(viewerWidth >= 560 ? 48 : 84);
  const statusColor = await status.evaluate((el) => getComputedStyle(el).color);
  const linkColor = await tryAgain.evaluate((el) => getComputedStyle(el).color);
  expect(linkColor).not.toBe(statusColor);

  await openApp(page, {
    ...lettered,
    textDetect: { fail: 'Text can be searched when the queue is done.' },
    settings: { ...lettered.settings, step_stages: [{ step: 'text' }] },
  });
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
  await page.locator('.fix-value[data-paints="text"]').click();
  const refused = page.getByRole('toolbar', { name: 'Text' }).getByRole('status');
  await expect(refused).toHaveText('Text can be searched when the queue is done.');
  await expect(refused.getByRole('button')).toHaveCount(0);
});
