import { expect, test } from '@playwright/test';
import { openApp, openUpscalerLibrary, showPane } from './app';
import { ready, withOutputs } from './fixtures';

const splitPhotoScenario = {
  ...ready,
  photos: 1,
  pairs: true,
  finished: true,
  outputs: { 1: [{ id: 'span', label: 'SPAN ×4', quality: 'Quick', seconds: 9 }] },
};

test('divider hit strip is >= 28 px at three vertical offsets while photo drag still pans', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openApp(page, splitPhotoScenario);
  await showPane(page, 'preview');

  const divider = page.locator('.compare-line');
  await expect(divider).toBeVisible();
  const lineBox = (await divider.boundingBox())!;
  expect(lineBox.width).toBeGreaterThanOrEqual(28);

  const centerX = lineBox.x + lineBox.width / 2;

  // Hit-test and drag at three vertical offsets (top 20%, middle 50%, bottom 80%) off-center by +10 px.
  for (const [fraction, targetDelta] of [
    [0.2, -70],
    [0.5, 60],
    [0.8, -50],
  ] as const) {
    const freshBox = (await divider.boundingBox())!;
    const cx = freshBox.x + freshBox.width / 2;
    const y = freshBox.y + freshBox.height * fraction;
    const hitOffset = 10;

    const hitTarget = await page.evaluate(
      ([x, py]) => {
        const el = document.elementFromPoint(x, py);
        return Boolean(el?.closest('.compare-line'));
      },
      [cx + hitOffset, y] as const,
    );
    expect(hitTarget, `hit test at offset ${fraction} (+10 px)`).toBe(true);

    const beforeVal = Number(await divider.getAttribute('aria-valuenow'));
    await page.mouse.move(cx + hitOffset, y);
    await page.mouse.down();
    await page.mouse.move(cx + hitOffset + targetDelta, y, { steps: 4 });
    await page.mouse.up();
    const afterVal = Number(await divider.getAttribute('aria-valuenow'));
    expect(afterVal, `divider moved from offset ${fraction}`).not.toBe(beforeVal);
  }

  // Zoom in and verify dragging on the photo away from the 28 px divider strip pans the stage.
  const well = page.locator('.preview-pane .canvas-well');
  await well.hover();
  const zoomIn = page.getByRole('button', { name: 'Zoom in' });
  for (let i = 0; i < 3; i++) await zoomIn.click();

  const stage = page.locator('.preview-pane .image-stage').first();
  const stageBefore = (await stage.boundingBox())!;
  const dividerNow = (await divider.boundingBox())!;
  const dividerValBefore = Number(await divider.getAttribute('aria-valuenow'));
  const panStartX = dividerNow.x + dividerNow.width + 60;
  const panStartY = dividerNow.y + dividerNow.height * 0.5;
  expect(panStartX).toBeGreaterThan(centerX - 400);

  await page.mouse.move(panStartX, panStartY);
  await page.mouse.down();
  await page.mouse.move(panStartX + 70, panStartY + 45, { steps: 5 });
  await page.mouse.up();

  const stageAfter = (await stage.boundingBox())!;
  expect(Math.hypot(stageAfter.x - stageBefore.x, stageAfter.y - stageBefore.y)).toBeGreaterThan(
    20,
  );
  expect(Number(await divider.getAttribute('aria-valuenow'))).toBe(dividerValBefore);
});

test('corner labels sit at top and M-hint appears only on pointer-over', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openApp(page, splitPhotoScenario);
  await showPane(page, 'preview');

  const wellBox = (await page.locator('.preview-pane .canvas-well').boundingBox())!;
  const labels = page.locator('.preview-pane .divider-labels');
  await expect(labels).toBeVisible();
  const labelsBox = (await labels.boundingBox())!;
  expect(labelsBox.y - wellBox.y).toBeLessThan(60);

  // Move pointer outside the canvas well; M-hint is not shown permanently.
  await page.mouse.move(5, 5);
  await expect(page.locator('.hold-m-hint')).toHaveCount(0);

  // Moving pointer into the canvas well reveals the M-hint.
  await page.locator('.preview-pane .canvas-well').hover();
  await expect(page.locator('.hold-m-hint')).toBeVisible();
});

test('B-3 view-switch segments use roving tabindex and E-5 moves readout+Fit+1:1 at 560 px', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openApp(page, { ...withOutputs, worker: 'ready', pairs: true });
  await showPane(page, 'media');
  await page.getByRole('tab', { name: /^Outputs/ }).click();
  await page.getByRole('button', { name: /^Show SPAN ×4\b.*Alpine lake 1\.jpg$/ }).click();
  await showPane(page, 'preview');

  // B-3: floating view-switch pill sits inside .canvas-well (not the header) and uses .seg-inline + roving tabindex.
  await expect(
    page
      .locator('.preview-pane .preview-header')
      .getByRole('radiogroup', { name: 'Comparison view' }),
  ).toHaveCount(0);
  const views = page
    .locator('.preview-pane .canvas-well')
    .getByRole('radiogroup', { name: 'Comparison view' });
  await expect(views).toHaveClass(/seg-inline/);
  await expect(views).toHaveClass(/comparison-view-pill/);
  const splitRadio = views.getByRole('radio', { name: 'Split' });
  const origRadio = views.getByRole('radio', { name: 'Original' });
  const resultRadio = views.getByRole('radio', { name: 'Result' });
  await expect(splitRadio).toHaveAttribute('tabindex', '0');
  await expect(origRadio).toHaveAttribute('tabindex', '-1');
  await expect(resultRadio).toHaveAttribute('tabindex', '-1');
  await splitRadio.focus();
  await page.keyboard.press('ArrowRight');
  await expect(resultRadio).toBeFocused();
  await expect(resultRadio).toHaveAttribute('aria-checked', 'true');
  await expect(resultRadio).toHaveAttribute('tabindex', '0');
  await expect(splitRadio).toHaveAttribute('tabindex', '-1');

  // E-5: at 1440 px (viewer > 560 px), readout + Fit + 1:1 are in the header; − / + / bg are in the HUD.
  const header = page.locator('.preview-pane .preview-header');
  await expect(header.locator('.viewer-zoom-header')).toBeVisible();
  await expect(header.locator('.viewer-zoom-header')).toContainText('100%');
  await expect(header.getByRole('button', { name: 'Fit', exact: true })).toBeVisible();
  await expect(header.getByRole('button', { name: '1:1', exact: true })).toBeVisible();

  const hud = page.locator('.preview-pane .canvas-well .zoom-hud');
  await expect(hud.getByRole('button', { name: 'Zoom out' })).toHaveCount(1);
  await expect(hud.getByRole('button', { name: 'Zoom in' })).toHaveCount(1);
  await expect(hud.getByRole('button', { name: /^Viewer background:/ })).toHaveCount(1);
  await expect(hud.getByRole('button', { name: 'Fit', exact: true })).toHaveCount(0);

  // Narrow viewer container (< 560 px): readout + Fit + 1:1 move into the HUD, readout stays visible,
  // and collapsed actions stay out of the accessibility tree until pointer-over (C3-11).
  await page.locator('.main-area').evaluate((el) => {
    (el as HTMLElement).style.width = '500px';
  });
  await page.mouse.move(5, 5);
  await expect(header.locator('.viewer-zoom-header')).toHaveCount(0);
  await expect(hud).toContainText('100%');
  await expect(hud.locator('.zoom-readout')).toBeVisible();
  await expect(hud.getByRole('button', { name: 'Fit', exact: true })).toHaveCount(0);
  await expect(hud.getByRole('button', { name: '1:1', exact: true })).toHaveCount(0);
  await page.locator('.preview-pane .canvas-well').hover();
  await expect(hud.getByRole('button', { name: 'Fit', exact: true })).toHaveCount(1);
  await expect(hud.getByRole('button', { name: '1:1', exact: true })).toHaveCount(1);
});

test('ModelExample switch fits long model names and divider stays behind sticky actions', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openApp(page, ready);
  await showPane(page, 'enhance');
  await openUpscalerLibrary(page);
  const dialog = page.getByRole('dialog', { name: 'Model library' });
  await expect(dialog).toBeVisible();

  // Select a model with a long display name and verify the segment stays within the example column.
  await dialog.getByRole('button', { name: /RealPLKSR ×4 NomosWebPhoto/ }).click();
  const example = dialog.locator('.example');
  const switcher = dialog.getByRole('radiogroup', { name: 'Example picture' });
  await expect(switcher).toBeVisible();
  const exBox = (await example.boundingBox())!;
  const swBox = (await switcher.boundingBox())!;
  expect(swBox.x + swBox.width).toBeLessThanOrEqual(exBox.x + exBox.width + 1);

  // Isolation keeps the example split handle inside its frame stacking context (below sticky actions).
  const frameIsolation = await dialog
    .locator('.example-frame')
    .evaluate((el) => getComputedStyle(el).isolation);
  expect(frameIsolation).toBe('isolate');
});
