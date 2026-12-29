import { expect, test, type Locator, type Page } from '@playwright/test';
import { classicScrollbars, contrastOnPage, openApp } from './app';
import { withOutputs } from './fixtures';

// Safari, and so WebKit on macOS, skips buttons with a plain Tab unless the "Press Tab to
// highlight each item" preference is on; Option+Tab does it.
const tabKey = (browserName: string) =>
  browserName === 'webkit' && process.platform === 'darwin' ? 'Alt+Tab' : 'Tab';

async function box(locator: Locator) {
  const rect = await locator.boundingBox();
  if (!rect) throw new Error('element has no bounding box');
  return rect;
}

async function openMedia(page: Page) {
  const button = page
    .getByRole('navigation', { name: 'Workspace' })
    .getByRole('button', { name: /^Media/ });
  if (await button.isVisible()) await button.click();
}

async function openThreeInBoxes(page: Page, width: number, height: number) {
  await page.setViewportSize({ width, height });
  // Scrollbars that take room, as on Windows and Linux, so the sizes below hold on every
  // platform (on a Mac they overlay, and the inspector's scrollbar would not narrow the canvas).
  await classicScrollbars(page);
  await openApp(page, { ...withOutputs, worker: 'ready' });
  const notNow = page.getByRole('button', { name: 'Not now' });
  if (await notNow.isVisible()) await notNow.click();
  await openMedia(page);
  await page
    .getByRole('tablist', { name: 'Media' })
    .getByRole('tab', { name: /^Outputs/ })
    .click();
  for (const label of ['Original', 'SPAN ×4', 'HAT-S ×4']) {
    await page.getByRole('checkbox', { name: `${label}, Alpine lake 1.jpg` }).check();
  }
  await page.getByRole('button', { name: 'Compare these 3' }).click();
  await expect(page.locator('.compare-pane .boxes .box')).toHaveCount(3);
  await page.evaluate(async () => {
    await Promise.all([...document.images].map((img) => img.decode().catch(() => {})));
  });
}

test.describe('Compare on small windows: hide the original', () => {
  for (const { width, height, canvas, before, after, stacked } of [
    {
      width: 880,
      height: 640,
      canvas: { width: 880, height: 367 },
      before: { width: 217, height: 145 },
      after: { width: 427, height: 285 },
      stacked: false,
    },
    {
      width: 1024,
      height: 700,
      canvas: { width: 465, height: 447 },
      before: { width: 220, height: 146 },
      after: { width: 277, height: 185 },
      stacked: true,
    },
    {
      width: 1280,
      height: 800,
      canvas: { width: 649, height: 579 },
      before: { width: 312, height: 208 },
      after: { width: 376, height: 251 },
      stacked: true,
    },
  ]) {
    test(`at ${width} × ${height}, hiding the original ${stacked ? 'stacks the two results' : 'keeps them side by side'} and M peeks`, async ({
      page,
    }) => {
      await openThreeInBoxes(page, width, height);
      // W-19 starts with Details folded below 720 px height and Media hidden below 1100 px with 3 slots;
      // unfold them here so this test checks the expanded-details / Media-visible geometry.
      const detailsBtn = page.locator('.compare-pane').getByRole('button', { name: 'Details' });
      if ((await detailsBtn.getAttribute('aria-pressed')) === 'false') await detailsBtn.click();
      const mediaBtn = page.locator('.compare-pane').getByRole('button', { name: 'Media' });
      if ((await mediaBtn.count()) > 0 && (await mediaBtn.getAttribute('aria-pressed')) === 'false')
        await mediaBtn.click();

      const wellBox = await box(page.locator('.compare-well'));
      expect(Math.round(wellBox.width)).toBe(canvas.width);
      expect(Math.round(wellBox.height)).toBe(canvas.height);
      // The start button is in the bar here, so it takes no height from the results.
      await expect(page.locator('.status-bar .start.scope-one')).toBeVisible();

      const imgs = page.locator('.compare-pane .box-well img');
      const beforeBoxes = await Promise.all([0, 1, 2].map((i) => box(imgs.nth(i))));
      expect(Math.round(beforeBoxes[1].width)).toBe(before.width);
      expect(Math.round(beforeBoxes[1].height)).toBe(before.height);

      const originalSrc = await imgs.nth(0).getAttribute('src');
      const spanSrc = await imgs.nth(1).getAttribute('src');
      const hatSrc = await imgs.nth(2).getAttribute('src');
      expect(originalSrc).toBeTruthy();
      expect(spanSrc).toBeTruthy();
      expect(hatSrc).toBeTruthy();
      expect(spanSrc).not.toBe(originalSrc);
      expect(hatSrc).not.toBe(originalSrc);

      const hideBtn = page
        .locator('.compare-pane')
        .getByRole('button', { name: 'Hide the original from the boxes' });
      await expect(hideBtn).toHaveAttribute('aria-pressed', 'false');
      await expect(hideBtn).toHaveAttribute(
        'title',
        'Hide the original, so the results get its room',
      );
      await hideBtn.click();

      const showBtn = page
        .locator('.compare-pane')
        .getByRole('button', { name: 'Show the original in the boxes' });
      await expect(showBtn).toHaveAttribute('aria-pressed', 'true');
      await expect(showBtn).toHaveAttribute('title', 'Show the original · hold M to look at it');

      const originalChip = page.locator('.compare-slot').first();
      await expect(originalChip).toHaveClass(/resting/);

      await expect(page.locator('.compare-pane .boxes .box')).toHaveCount(2);
      const boxBars = page.locator('.compare-pane .box-bar .slot-number');
      await expect(boxBars).toHaveText(['2', '3']);
      await expect(page.getByRole('group', { name: 'Slot 1 details' })).toHaveCount(0);
      await expect(page.getByRole('group', { name: 'Slot 2 details' })).toBeVisible();
      await expect(page.getByRole('group', { name: 'Slot 3 details' })).toBeVisible();

      const afterFirst = await box(imgs.nth(0));
      const afterSecond = await box(imgs.nth(1));
      expect(Math.round(afterFirst.width)).toBe(after.width);
      expect(Math.round(afterFirst.height)).toBe(after.height);

      if (stacked) {
        expect(Math.abs(afterFirst.x - afterSecond.x)).toBeLessThan(2);
        expect(afterSecond.y).toBeGreaterThan(afterFirst.y + afterFirst.height);
      } else {
        expect(Math.abs(afterFirst.y - afterSecond.y)).toBeLessThan(2);
        expect(afterSecond.x).toBeGreaterThan(afterFirst.x + afterFirst.width);
      }

      // Holding M shows the original in every box without changing layout.
      await page.keyboard.down('m');
      await expect(imgs.nth(0)).toHaveAttribute('src', originalSrc!);
      await expect(imgs.nth(1)).toHaveAttribute('src', originalSrc!);
      await expect(
        page.locator('.compare-pane [role="status"]').filter({ hasText: 'Showing the original' }),
      ).toHaveCount(1);
      const peekFirst = await box(imgs.nth(0));
      expect(peekFirst.width).toBeCloseTo(afterFirst.width, 0);
      expect(peekFirst.y).toBeCloseTo(afterFirst.y, 0);

      await page.keyboard.up('m');
      await expect(imgs.nth(0)).toHaveAttribute('src', spanSrc!);
      await expect(imgs.nth(1)).toHaveAttribute('src', hatSrc!);
      await expect(
        page.locator('.compare-pane [role="status"]').filter({ hasText: 'Showing the original' }),
      ).toHaveCount(0);

      // Switching to Slider shows the original again, and reopening Compare resets it too.
      await page.getByRole('radio', { name: 'Slider' }).click();
      await expect(page.getByRole('slider')).toBeVisible();
      await page.getByRole('radio', { name: 'Boxes' }).click();
      await expect(page.locator('.compare-pane .boxes .box')).toHaveCount(3);
      await expect(
        page
          .locator('.compare-pane')
          .getByRole('button', { name: 'Hide the original from the boxes' }),
      ).toHaveAttribute('aria-pressed', 'false');

      await page
        .locator('.compare-pane')
        .getByRole('button', { name: 'Hide the original from the boxes' })
        .click();
      await page.locator('.compare-pane').getByRole('button', { name: 'Done' }).click();
      await openMedia(page);
      await page.getByRole('button', { name: 'Compare these 3' }).click();
      // ComparePane preserves hidden slots across enter/exit.
      await expect(page.locator('.compare-pane .boxes .box')).toHaveCount(2);
    });
  }

  test('four slots keep three boxes two across, removing the original removes the button, and ? names both', async ({
    page,
    browserName,
  }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await openApp(page, { ...withOutputs, worker: 'ready' });
    const notNow = page.getByRole('button', { name: 'Not now' });
    if (await notNow.isVisible()) await notNow.click();
    await page
      .getByRole('tablist', { name: 'Media' })
      .getByRole('tab', { name: /^Outputs/ })
      .click();
    for (const label of ['Original', 'SPAN ×4', 'HAT-S ×4', 'RealESRGAN ×4']) {
      await page.getByRole('checkbox', { name: `${label}, Alpine lake 1.jpg` }).check();
    }
    await page.getByRole('button', { name: 'Compare these 4' }).click();
    await expect(page.locator('.compare-pane .boxes .box')).toHaveCount(4);

    // Help tip includes the hide-original and hold-M sentence.
    await page.getByRole('button', { name: 'About Compare' }).click();
    await expect(
      page.getByText(/The eye hides a slot, D folds the details; hold M for the original\./),
    ).toBeVisible();

    // Eye button sits before × in tab order and toggles with keyboard.
    const hideBtn = page
      .locator('.compare-pane')
      .getByRole('button', { name: 'Hide the original from the boxes' });
    await hideBtn.focus();
    await page.keyboard.press('Space');
    await expect(
      page.locator('.compare-pane').getByRole('button', { name: 'Show the original in the boxes' }),
    ).toHaveAttribute('aria-pressed', 'true');
    await page.keyboard.press(tabKey(browserName));
    await expect(page.getByRole('button', { name: 'Remove Original from Compare' })).toBeFocused();

    // Hidden chip matches .resting contrast from Slider.
    const hiddenLabelContrast = await contrastOnPage(
      page.locator('.compare-slot.resting .slot-label').first(),
    );
    expect(hiddenLabelContrast).toBeGreaterThan(2);

    const boxes = page.locator('.compare-pane .boxes .box');
    await expect(boxes).toHaveCount(3);
    const b0 = await box(boxes.nth(0));
    const b1 = await box(boxes.nth(1));
    const b2 = await box(boxes.nth(2));
    // Two across: box 1 is beside box 0, box 2 is below box 0.
    expect(b1.x).toBeGreaterThan(b0.x + b0.width * 0.5);
    expect(Math.abs(b1.y - b0.y)).toBeLessThan(2);
    expect(b2.y).toBeGreaterThan(b0.y + b0.height * 0.5);

    // Removing the original's slot removes the eye button.
    await page.getByRole('button', { name: 'Remove Original from Compare' }).click();
    await expect(
      page.locator('.compare-pane').getByRole('button', { name: /(Hide|Show) the original/i }),
    ).toHaveCount(0);
    await expect(boxes).toHaveCount(3);
  });

  test('at 880 × 640, two results with the original and details hidden fill the canvas', async ({
    page,
  }) => {
    await openThreeInBoxes(page, 880, 640);
    // Below 720 px height, Details starts folded; ensure it is folded.
    const detailsToggle = page.locator('.compare-pane').getByRole('button', { name: 'Details' });
    await expect(detailsToggle).toBeVisible();
    await expect(detailsToggle).toHaveAttribute('aria-pressed', 'false');
    await expect(page.locator('.compare-details')).toHaveClass(/folded/);
    const foldedHeight = (await box(page.locator('.compare-details'))).height;
    expect(foldedHeight).toBeLessThanOrEqual(28);

    // With 3 boxes and details folded, each image is already taller than with details expanded (217 × 145).
    const imgs = page.locator('.compare-pane .box-well img');
    const threeFolded = await box(imgs.nth(1));
    expect(Math.round(threeFolded.width)).toBeGreaterThan(217);
    expect(Math.round(threeFolded.height)).toBeGreaterThan(145);

    // Hide the original so the two results take the full canvas height.
    await page
      .locator('.compare-pane')
      .getByRole('button', { name: 'Hide the original from the boxes' })
      .click();
    await expect(page.locator('.compare-pane .boxes .box')).toHaveCount(2);

    const firstBox = await box(page.locator('.compare-pane .boxes .box').nth(0));
    const first = await box(imgs.nth(0));
    const second = await box(imgs.nth(1));
    // Today (with details expanded at 880 x 640), the well is 367 px tall and each box is 367 px tall.
    // With details folded to 22 px, the well and result boxes gain > 50 px of height.
    const wellBox = await box(page.locator('.compare-well'));
    expect(wellBox.height).toBeGreaterThan(410);
    expect(firstBox.height).toBeGreaterThan(410);
    expect(Math.round(first.width)).toBeGreaterThanOrEqual(427);
    expect(Math.round(first.height)).toBeGreaterThanOrEqual(285);
    expect(Math.round(second.width)).toBeGreaterThanOrEqual(427);
    expect(Math.round(second.height)).toBeGreaterThanOrEqual(285);
    // Unfolding details shrinks the well and box height back down.
    await page.keyboard.press('d');
    await expect(detailsToggle).toHaveAttribute('aria-pressed', 'true');
    const expandedWell = await box(page.locator('.compare-well'));
    expect(expandedWell.height).toBeLessThan(wellBox.height - 30);
  });
});
