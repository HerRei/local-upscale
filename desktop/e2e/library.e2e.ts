import { expect, test, type Page } from '@playwright/test';
import { openApp, openUpscalerLibrary, showPane } from './app';
import { empty, glass, photoTimes, ready, upscale, withEdits, withOutputs } from './fixtures';
import { emit, failDownload, finishDownload, hostCalls, progressDownload } from './fake-host';

const mediaTabs = (page: Page) => page.getByRole('tablist', { name: 'Media' });
const mainTabs = (page: Page) => page.getByRole('tablist', { name: 'Main pane' });
const tick = (page: Page, label: string) => page.getByRole('checkbox', { name: label });

test.describe('Inputs and Outputs tabs', () => {
  test('Inputs lists the queued media and Outputs groups results under their picture', async ({
    page,
  }) => {
    await openApp(page, withOutputs);
    await expect(mediaTabs(page).getByRole('tab', { name: 'Inputs' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    await expect(page.getByRole('button', { name: /^Alpine lake 2\.jpg/ })).toBeVisible();

    await mediaTabs(page).getByRole('tab', { name: 'Outputs' }).click();
    const outputs = page.getByRole('group', { name: 'Outputs' });
    await expect(outputs.getByText('3 outputs')).toBeVisible();
    await expect(outputs.getByText('1 output', { exact: true })).toBeVisible();
    await expect(tick(page, 'HAT-S ×4, Alpine lake 1.jpg')).not.toBeChecked();
    // Nothing picked: no Compare bar at all.
    await expect(page.getByText(/of 4 chosen/)).toHaveCount(0);
    await expect(page.getByRole('button', { name: /^Compare these/ })).toHaveCount(0);

    await page.getByRole('button', { name: /^Alpine lake 1\.jpg 3 outputs$/ }).click();
    await expect(tick(page, 'HAT-S ×4, Alpine lake 1.jpg')).toHaveCount(0);
    await page.getByRole('button', { name: /^Alpine lake 1\.jpg 3 outputs$/ }).click();
    await expect(tick(page, 'HAT-S ×4, Alpine lake 1.jpg')).toBeVisible();

    await mediaTabs(page).getByRole('tab', { name: 'Inputs' }).click();
    await expect(page.getByRole('button', { name: /^Alpine lake 1\.jpg/ })).toBeVisible();
  });

  test('Edit results are listed under their input like the upscales and can be compared', async ({
    page,
  }) => {
    await openApp(page, withEdits);
    await mediaTabs(page).getByRole('tab', { name: 'Outputs 3' }).click();
    const outputs = page.getByRole('group', { name: 'Outputs' });
    await expect(outputs.getByText('3 outputs')).toBeVisible();
    const edits = tick(page, 'FLUX.2 klein 4B, Alpine lake 1.jpg');
    await expect(edits).toHaveCount(2);
    await expect(outputs.getByText('512 × 320 · PNG · 1:01')).toBeVisible();
    await expect(outputs.getByText('512 × 320 · PNG · 48 s')).toBeVisible();
    await expect(outputs.getByText('Quick · 4× · PNG · 31 s')).toBeVisible();
    await expect(
      page.getByRole('button', { name: /^Show FLUX\.2 klein 4B\b.*Alpine lake 1\.jpg$/ }).first(),
    ).toHaveAttribute('title', 'Show this result\nMake it dusk');
    await tick(page, 'Original, Alpine lake 1.jpg').check();
    await edits.first().check();
    await page.getByRole('button', { name: 'Compare these 2' }).click();
    await expect(
      page.getByRole('list', { name: 'Compared items' }).getByRole('listitem'),
    ).toHaveCount(2);
    await expect(page.getByRole('alert')).toHaveCount(0);
  });

  for (const width of [1380, 880])
    test(`a group header is a control, its rows look pickable and fit at ${width} px`, async ({
      page,
    }) => {
      await page.setViewportSize({ width, height: 800 });
      await openApp(page, withEdits);
      const toMedia = page
        .getByRole('navigation', { name: 'Workspace' })
        .getByRole('button', { name: /^Media/ });
      if (await toMedia.isVisible()) await toMedia.click();
      await mediaTabs(page).getByRole('tab', { name: 'Outputs 3' }).click();
      const header = page.getByRole('button', { name: /^Alpine lake 1\.jpg 3 outputs$/ });
      await expect(header).toHaveAttribute('aria-expanded', 'true');
      await expect(header).toHaveAttribute('title', 'Hide outputs');
      await expect(header).toHaveCSS('cursor', 'pointer');
      await header.hover();
      await expect(header).not.toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
      const row = tick(page, 'SPAN ×4, Alpine lake 1.jpg');
      await expect(row).toHaveAttribute('title', 'Pick for Compare');
      await expect(row).toHaveCSS('cursor', 'pointer');
      const list = await page.getByRole('group', { name: 'Outputs' }).boundingBox();
      for (const part of [header, row]) {
        const box = await part.boundingBox();
        expect(box!.x).toBeGreaterThanOrEqual(list!.x);
        expect(box!.x + box!.width).toBeLessThanOrEqual(list!.x + list!.width);
      }
      expect(
        await page
          .getByRole('group', { name: 'Outputs' })
          .evaluate((el) => el.scrollWidth <= el.clientWidth),
      ).toBe(true);
      await header.focus();
      await page.keyboard.press('Enter');
      await expect(header).toHaveAttribute('aria-expanded', 'false');
      await page.keyboard.press('Space');
      await expect(header).toHaveAttribute('aria-expanded', 'true');
    });

  test('a click on an output row shows it in the centre, the box at its end only picks', async ({
    page,
  }) => {
    await openApp(page, withEdits);
    await mediaTabs(page).getByRole('tab', { name: 'Outputs 3' }).click();
    const row = page.getByRole('button', { name: /^Show SPAN ×4\b.*Alpine lake 1\.jpg$/ });
    await row.click();
    await expect(row.locator('xpath=..')).toHaveClass(/selected/);
    await expect(page.locator('.result-image')).toBeVisible();
    await expect(page.locator('.divider-labels')).toContainText('SPAN ×4');
    await expect(page.getByText(/of 4 chosen/)).toHaveCount(0);
    const edit = page
      .getByRole('button', { name: /^Show FLUX\.2 klein 4B\b.*Alpine lake 1\.jpg$/ })
      .first();
    await tick(page, 'FLUX.2 klein 4B, Alpine lake 1.jpg').first().click();
    await expect(page.getByText(/^1 of 4 chosen/)).toBeVisible();
    await expect(row.locator('xpath=..')).toHaveClass(/selected/);
    await edit.click();
    await expect(page.locator('.divider-labels')).toContainText('FLUX.2 klein 4B');
    await expect(edit.locator('xpath=..')).toHaveClass(/selected/);
  });

  test('both tabs have an empty state', async ({ page }) => {
    await openApp(page, empty);
    await expect(page.getByText('No files yet')).toBeVisible();
    await mediaTabs(page)
      .getByRole('tab', { name: /^Outputs/ })
      .click();
    await expect(page.getByText('Results appear here as they finish.')).toBeVisible();

    await openApp(page, upscale);
    await mediaTabs(page)
      .getByRole('tab', { name: /^Outputs/ })
      .click();
    await expect(page.getByText('Results appear here as they finish.')).toBeVisible();
  });
});

test.describe('Compare', () => {
  const original = 'Original, Alpine lake 1.jpg';
  const span = 'SPAN ×4, Alpine lake 1.jpg';
  const hat = 'HAT-S ×4, Alpine lake 1.jpg';
  const esrgan = 'RealESRGAN ×4, Alpine lake 1.jpg';
  const slots = (page: Page) =>
    page.getByRole('list', { name: 'Compared items' }).getByRole('listitem');

  async function openOutputs(page: Page): Promise<void> {
    await openApp(page, withOutputs);
    await mediaTabs(page)
      .getByRole('tab', { name: /^Outputs/ })
      .click();
  }

  test('picking never opens Compare, and with fewer than two picks there is nothing to open', async ({
    page,
  }) => {
    await openOutputs(page);
    const compareTab = mainTabs(page).getByRole('tab', { name: 'Compare' });
    const previewTab = mainTabs(page).getByRole('tab', { name: 'Preview' });
    await expect(previewTab).toHaveAttribute('aria-selected', 'true');
    await expect(compareTab).toBeDisabled();
    await tick(page, span).check();
    await expect(slots(page)).toHaveCount(0);
    await expect(page.getByRole('button', { name: /^Compare these/ })).toHaveCount(0);
    await expect(compareTab).toBeDisabled();
    await tick(page, hat).check();
    await expect(page.getByText('2 of 4 chosen')).toBeVisible();
    // Two picks offer the button, and the centre stays on the preview until opened.
    await expect(page.getByRole('button', { name: 'Compare these 2' })).toBeVisible();
    await expect(previewTab).toHaveAttribute('aria-selected', 'true');
    await expect(compareTab).toHaveAttribute('aria-selected', 'false');
    await expect(page.getByRole('slider')).toHaveCount(0);

    await page.getByRole('button', { name: 'Compare these 2' }).click();
    await expect(compareTab).toHaveAttribute('aria-selected', 'true');
    await expect(page.getByRole('button', { name: /^Compare these/ })).toHaveCount(0);
    await previewTab.click();
    await expect(previewTab).toHaveAttribute('aria-selected', 'true');
    await expect(page.getByRole('button', { name: 'Compare these 2' })).toBeVisible();

    await page.getByRole('button', { name: 'Compare these 2' }).click();
    await page.keyboard.press('Escape');
    await expect(previewTab).toHaveAttribute('aria-selected', 'true');
    await page.getByRole('button', { name: 'Compare these 2' }).click();
    await tick(page, hat).uncheck();
    await expect(previewTab).toHaveAttribute('aria-selected', 'true');
    await expect(compareTab).toBeDisabled();
    await expect(page.getByText('1 of 4 chosen')).toBeVisible();
  });

  test('two picks use the slider, in slot order, and can be swapped', async ({ page }) => {
    await openOutputs(page);
    await tick(page, original).check();
    await tick(page, hat).check();
    await expect(page.getByText('2 of 4 chosen')).toBeVisible();
    await page.getByRole('button', { name: 'Compare these 2' }).click();

    await expect(mainTabs(page).getByRole('tab', { name: 'Compare' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    await expect(
      page.getByRole('slider', { name: /Divider between slot 1 and slot 2/ }),
    ).toBeVisible();
    await expect(slots(page).nth(0)).toContainText('Original');
    await expect(slots(page).nth(1)).toContainText('HAT-S ×4');

    await page.getByRole('button', { name: 'Swap slots 1 and 2' }).click();
    await expect(slots(page).nth(0)).toContainText('HAT-S ×4');
    await expect(slots(page).nth(1)).toContainText('Original');
    expect((await hostCalls(page, 'request_compare')).at(-1)?.args).toEqual({
      picks: [
        { kind: 'output', media_id: 'photo-1', job_id: 'hat' },
        { kind: 'original', media_id: 'photo-1' },
      ],
    });
  });

  test('the slider needs two versions of one image; boxes take different images', async ({
    page,
  }) => {
    await openOutputs(page);
    await tick(page, span).check();
    await tick(page, 'SPAN ×4, Alpine lake 2.jpg').check();
    await expect(page.getByText('The slider needs two versions of the same image')).toHaveCount(0);
    await page.getByRole('button', { name: 'Compare these 2' }).click();
    await expect(page.getByText(/The slider needs two versions of the same image/)).toBeVisible();
    await page.getByRole('radio', { name: 'Boxes' }).click();
    await expect(page.getByRole('slider')).toHaveCount(0);
    await expect(slots(page)).toHaveCount(2);
  });

  test('three or four picks switch to boxes and the fifth is refused', async ({ page }) => {
    await openOutputs(page);
    for (const label of [original, span, hat]) await tick(page, label).check();
    await page.getByRole('button', { name: 'Compare these 3' }).click();
    await expect(page.getByRole('radio', { name: 'Boxes' })).toBeChecked();
    await expect(page.getByRole('slider')).toHaveCount(0);
    await expect(slots(page)).toHaveCount(3);

    // W-19 starts with the Media list hidden below 1100 px when Compare opens with 3+ slots.
    const mediaBtn = page
      .locator('.compare-pane')
      .getByRole('button', { name: 'Media', exact: true });
    if ((await mediaBtn.count()) > 0 && (await mediaBtn.getAttribute('aria-pressed')) === 'false')
      await mediaBtn.click();

    await mediaTabs(page)
      .getByRole('tab', { name: /^Outputs/ })
      .click();
    await tick(page, esrgan).check();
    await expect(page.getByText('4 of 4 chosen')).toBeVisible();
    await expect(tick(page, 'SPAN ×4, Alpine lake 2.jpg')).toBeDisabled();
    await expect(slots(page)).toHaveCount(4);
  });

  test('removing a slot closes Compare below two', async ({ page }) => {
    await openOutputs(page);
    for (const label of [original, span, hat]) await tick(page, label).check();
    await page.getByRole('button', { name: 'Compare these 3' }).click();

    await page.getByRole('button', { name: 'Remove SPAN ×4 from the compare' }).click();
    await expect(slots(page)).toHaveCount(2);
    await page.getByRole('button', { name: 'Remove HAT-S ×4 from the compare' }).click();
    await expect(mainTabs(page).getByRole('tab', { name: 'Preview' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    await expect(mainTabs(page).getByRole('tab', { name: 'Compare' })).toBeDisabled();
    await expect(slots(page)).toHaveCount(0);
    await mediaTabs(page)
      .getByRole('tab', { name: /^Outputs/ })
      .click();
    await expect(page.getByText('1 of 4 chosen')).toBeVisible();
  });
});

test.describe('Help buttons', () => {
  async function expectShown(page: Page, name: string): Promise<void> {
    const tip = page.getByRole('button', { name });
    const text = page.getByRole('tooltip').filter({ visible: true });
    await expect(text).toHaveCount(1);
    const box = (await text.boundingBox())!;
    const view = page.viewportSize()!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.y).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(view.width);
    expect(box.y + box.height).toBeLessThanOrEqual(view.height);
    // Nothing covers the text: the element at its centre is the text itself.
    const covered = await text.evaluate((node) => {
      const r = node.getBoundingClientRect();
      (node as HTMLElement).style.pointerEvents = 'auto';
      const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
      (node as HTMLElement).style.pointerEvents = '';
      return !hit || !node.contains(hit);
    });
    expect(covered).toBe(false);
    // And it is not clipped by an ancestor: its full height is inside the clipped area.
    const clipped = await text.evaluate((node) => {
      const r = node.getBoundingClientRect();
      for (let el = node.parentElement; el; el = el.parentElement) {
        if (getComputedStyle(el).overflow === 'visible') continue;
        const a = el.getBoundingClientRect();
        if (r.bottom > a.bottom + 0.5 || r.right > a.right + 0.5 || r.top < a.top - 0.5)
          return true;
      }
      return false;
    });
    expect(clipped).toBe(false);
    await tip.blur();
  }

  test('every ? opens by click and by keyboard with its text fully visible', async ({ page }) => {
    await openApp(page, withOutputs);
    await showPane(page, 'media');
    await page.getByRole('tab', { name: 'Outputs' }).click();
    await page.getByRole('checkbox', { name: 'Original, Alpine lake 1.jpg' }).check();
    await page.getByRole('checkbox', { name: 'HAT-S ×4, Alpine lake 1.jpg' }).check();
    await page.getByRole('button', { name: 'Compare these 2' }).click();
    await expect(page.getByRole('slider')).toBeVisible();
    await showPane(page, 'preview');
    // The left pane (Inputs, Outputs, Compare bar) has no ? button; the Compare tab has one.
    await expect(page.getByRole('button', { name: 'About Compare' })).toHaveCount(1);
    const tip = page.getByRole('button', { name: 'About Compare' });
    await tip.click();
    await expectShown(page, 'About Compare');
    await page.keyboard.press('Escape');
    await expect(page.getByRole('tooltip').filter({ visible: true })).toHaveCount(0);
    await tip.focus();
    await page.keyboard.press('?');
    await expectShown(page, 'About Compare');
    await page.keyboard.press('Escape');
    await expect(page.getByRole('tooltip').filter({ visible: true })).toHaveCount(0);
  });

  test('the ? next to Try others shows its text inside the Plan sheet', async ({ page }) => {
    await openApp(page, withOutputs);
    await showPane(page, 'enhance');
    await page.locator('.foot-plan').click();
    await page.getByRole('button', { name: 'About Try others' }).click();
    await expectShown(page, 'About Try others');
  });
});

test.describe('Clear', () => {
  test('asks first, Cancel and Escape keep the list, Clear empties it', async ({ page }) => {
    await openApp(page, withOutputs);
    await showPane(page, 'media');
    const openClear = async () => {
      await page.getByRole('button', { name: 'More media actions' }).click();
      await page.getByRole('menuitem', { name: 'Clear', exact: true }).click();
    };
    const dialog = page.getByRole('dialog');
    await openClear();
    await expect(dialog).toContainText('Clear all 2 items from the list?');
    await expect(dialog).toContainText('not deleted');
    await dialog.getByRole('button', { name: 'Cancel' }).click();
    await expect(dialog).toHaveCount(0);
    expect(await hostCalls(page, 'clear_media')).toHaveLength(0);
    await openClear();
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
    expect(await hostCalls(page, 'clear_media')).toHaveLength(0);
    await page.getByText('Alpine lake 2.jpg').first().waitFor();
    await openClear();
    await dialog.getByRole('button', { name: 'Clear', exact: true }).click();
    await expect(dialog).toHaveCount(0);
    await expect.poll(async () => (await hostCalls(page, 'clear_media')).length).toBe(1);
    await expect(page.getByText('No files yet')).toBeVisible();
  });

  test('Unpick all drops the picks without asking, Clear list empties the Outputs list after asking', async ({
    page,
  }) => {
    await openApp(page, withOutputs);
    await showPane(page, 'media');
    await page.getByRole('tab', { name: 'Outputs' }).click();
    await page.getByRole('checkbox', { name: 'Original, Alpine lake 1.jpg' }).check();
    await expect(page.getByText(/^1 of 4 chosen · Unpick all/)).toBeVisible();
    await page.getByRole('button', { name: 'Unpick all' }).click();
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expect(page.getByText(/of 4 chosen/)).toHaveCount(0);
    expect(await hostCalls(page, 'clear_results')).toHaveLength(0);
    await page.getByRole('button', { name: 'More output actions' }).click();
    await page.getByRole('menuitem', { name: 'Clear list', exact: true }).click();
    const dialog = page.getByRole('dialog');
    await expect(dialog).toContainText('Clear all 4 outputs from the list?');
    await expect(dialog).toContainText('The files stay in their folders');
    await dialog.getByRole('button', { name: 'Cancel' }).click();
    expect(await hostCalls(page, 'clear_results')).toHaveLength(0);
    await page.getByRole('button', { name: 'More output actions' }).click();
    await page.getByRole('menuitem', { name: 'Clear list', exact: true }).click();
    await dialog.getByRole('button', { name: 'Clear', exact: true }).click();
    await expect.poll(async () => (await hostCalls(page, 'clear_results')).length).toBe(1);
  });
});

test.describe('Concurrent model downloads', () => {
  test('shows up to 3 active downloads and a queued 4th with independent progress, cancel, and error', async ({
    page,
  }) => {
    await openApp(page, {
      ...empty,
      worker: 'ready',
      concurrentDownloads: true,
      installed: [],
    });
    await emit(page, 'native-menu-action', 'view.models');
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library.getByRole('button', { name: /^Upscale photos/ }).click();

    const startModelDownload = async (rowName: RegExp) => {
      await library.getByRole('button', { name: rowName }).click();
      const button = library.getByRole('button', { name: /^Download / });
      await expect(button).toBeEnabled();
      await button.click();
    };

    await startModelDownload(/HAT-L ×4 ImageNet/);
    await startModelDownload(/SwinIR ×4 Real/);
    await startModelDownload(/HAT-S ×4/);
    await startModelDownload(/Real-ESRGAN ×4/);

    const panel = library.getByRole('region', { name: 'Model downloads' });
    await expect(panel).toContainText('Downloads · 3 active · 1 waiting');
    await expect(panel.getByRole('progressbar')).toHaveCount(3);
    await expect(panel).toContainText('Waiting');

    await progressDownload(page, 'hat_l_x4_imagenet', 35);
    await progressDownload(page, 'swinir_m_real_x4_gan', 80);
    await expect(panel).toContainText('58 of 166 MB');
    await expect(panel).toContainText('54 of 67 MB');
    await expect(panel).not.toContainText('35%');
    await expect(panel).not.toContainText('80%');

    // Cancelling one active download promotes the 4th waiting download without blocking others.
    await panel.getByRole('button', { name: /Cancel .*SwinIR/ }).click();
    await expect(panel).toContainText('Downloads · 3 active');
    await expect(panel).not.toContainText('waiting');
    await expect(panel.getByRole('progressbar')).toHaveCount(3);

    // Failing one download shows its own error without affecting the other two.
    await failDownload(page, 'hat_s_x4', 'checksum mismatch');
    const alert = panel.getByRole('alert');
    await expect(alert).toContainText('Checksum mismatch.');
    await expect(alert.getByRole('button', { name: 'Try HAT-S ×4 again' })).toBeVisible();
    await expect(panel).toContainText('Downloads · 2 active');
    await alert.getByRole('button', { name: /Dismiss/ }).click();
    await expect(panel.getByRole('alert')).toHaveCount(0);

    // Completing the remaining two clears the Downloads bar.
    await finishDownload(page, 'hat_l_x4_imagenet');
    await finishDownload(page, 'realesrgan_x4plus');
    await expect(panel).toHaveCount(0);
  });

  for (const theme of [
    { name: 'dark', appearance: 'dark', colour_blind_palette: false },
    { name: 'light', appearance: 'light', colour_blind_palette: false },
    { name: 'colour-blind', appearance: 'dark', colour_blind_palette: true },
  ]) {
    test(`renders active downloads without overflow in ${theme.name} theme at 880x640`, async ({
      page,
    }) => {
      await page.setViewportSize({ width: 880, height: 640 });
      await openApp(page, {
        ...empty,
        worker: 'ready',
        concurrentDownloads: true,
        installed: [],
        settings: {
          appearance: theme.appearance,
          colour_blind_palette: theme.colour_blind_palette,
        },
      });
      await emit(page, 'native-menu-action', 'view.models');
      const library = page.getByRole('dialog', { name: 'Model library' });
      await library.getByRole('button', { name: /^Upscale photos/ }).click();
      await library.getByRole('button', { name: /HAT-L ×4 ImageNet/ }).click();
      await library.getByRole('button', { name: /^Download / }).click();
      await library.getByRole('button', { name: /SwinIR ×4 Real/ }).click();
      await library.getByRole('button', { name: /^Download / }).click();
      await progressDownload(page, 'hat_l_x4_imagenet', 45);
      await progressDownload(page, 'swinir_m_real_x4_gan', 65);

      const panel = library.getByRole('region', { name: 'Model downloads' });
      await expect(panel).toBeVisible();
      const noOverflow = await library.evaluate(
        (el) => el.scrollWidth <= el.clientWidth + 1 && el.scrollHeight <= el.clientHeight + 1,
      );
      expect(noOverflow).toBe(true);
    });
  }
});

test.describe('the WindowSeat sizes', () => {
  test('are listed in the fix group at both window sizes and nothing in the rows or the details is cut', async ({
    page,
  }) => {
    await openApp(page, { ...glass, installed: ['windowseat_q3'] });
    await emit(page, 'native-menu-action', 'view.models');
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library.getByRole('button', { name: /^Fix noise, blur, JPEG, colour/ }).click();
    const familyRow = library.getByRole('button', { name: /^WindowSeat\s*3 sizes/ });
    await expect(familyRow).toBeVisible();
    await expect(familyRow).toContainText('Installed');
    await familyRow.click();
    const quants = library.getByRole('list', { name: 'Sizes of this model' });
    const sizes = ['Small', 'Medium', 'Large'].map((name) =>
      quants.getByRole('button', { name: new RegExp(`^${name}, Q\\d`) }),
    );
    for (const size of sizes) await expect(size).toBeVisible();
    const cutIn = (root: ReturnType<typeof library.locator>) =>
      root
        .locator('.name, .role, .right, .pill, h3, dd, dt, p, button')
        .evaluateAll((els) =>
          els
            .filter((el) => el.scrollWidth > el.clientWidth + 1)
            .map((el) => el.textContent?.trim().slice(0, 40)),
        );
    for (const size of sizes) {
      await size.click();
      await expect(library.getByLabel('Model details').getByRole('heading')).toHaveText(
        'WindowSeat',
      );
      await expect(size).toHaveAttribute('aria-current', 'true');
      expect(await cutIn(library.locator('.row').filter({ hasText: 'Labs' }))).toEqual([]);
      expect(await cutIn(library.getByLabel('Model details'))).toEqual([]);
    }
    const fits = await library.evaluate(
      (el) => el.scrollWidth <= el.clientWidth + 1 && el.scrollHeight <= el.clientHeight + 1,
    );
    expect(fits).toBe(true);
  });
});

test.describe('Model library examples', () => {
  const openLibrary = async (page: Page, group: RegExp) => {
    await emit(page, 'native-menu-action', 'view.models');
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library.getByRole('button', { name: group }).click();
    return library;
  };

  test('the example frame stays where it is when the next size is selected', async ({ page }) => {
    await openApp(page, ready);
    const library = await openLibrary(page, /^Upscale photos/);
    await library.getByRole('button', { name: /^HAT-S ×4/ }).click();
    const frame = library.locator('.example-frame');
    await expect(frame).toBeVisible();
    const small = await frame.boundingBox();
    await library.getByRole('button', { name: /^HAT-L ×4 ImageNet/ }).click();
    await expect(library.getByRole('heading', { name: 'HAT-L ×4' })).toBeVisible();
    const large = await frame.boundingBox();
    expect(large).toEqual(small);
    // Three segments: the model's own picture and the other size, in place.
    const switchGroup = library.getByRole('radiogroup', { name: 'Example picture' });
    await expect(switchGroup.getByRole('radio')).toHaveText(['Original', 'Large', 'Small']);
    await switchGroup.getByRole('radio', { name: 'Small' }).click();
    await expect(frame.locator('img.example-after-img')).toHaveAttribute('src', /hat-s-x4-after/);
    expect(await frame.boundingBox()).toEqual(small);
  });

  test('DDColor flips between Whole and Detail and Original holds in both', async ({ page }) => {
    await page.setViewportSize({ width: 1024, height: 700 });
    await openApp(page, ready);
    const library = await openLibrary(page, /^Fix noise, blur, JPEG, colour/);
    await library.getByRole('button', { name: /^DDColor/ }).click();
    const picture = library.locator('.example-frame img.example-after-img');
    await expect(picture).toHaveAttribute('src', /ddcolor-modelscope-whole-after/);
    const views = library.getByRole('radiogroup', { name: 'View' });
    await views.getByRole('radio', { name: 'Detail' }).click();
    await expect(picture).toHaveAttribute('src', /ddcolor-modelscope-after/);
    // Press and hold away from the split handle shows Original, in the detail and in the whole picture.
    const box = (await library.locator('.example-frame').boundingBox())!;
    await page.mouse.move(box.x + box.width * 0.25, box.y + box.height * 0.5);
    await page.mouse.down();
    await expect(picture).toHaveAttribute('src', /colour-before/);
    await page.mouse.up();
    await views.getByRole('radio', { name: 'Whole' }).click();
    await page.mouse.move(box.x + box.width * 0.25, box.y + box.height * 0.5);
    await page.mouse.down();
    await expect(picture).toHaveAttribute('src', /colour-whole-before/);
    await page.mouse.up();
    // Nothing in the details pane is cut at 1024 × 700: it scrolls, never clips sideways.
    const aside = library.getByLabel('Model details');
    const overflow = await aside.evaluate((element) => element.scrollWidth - element.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);
    await library.getByRole('button', { name: 'About this picture' }).click();
    const about = library.getByRole('button', { name: 'Source ↗' });
    await about.scrollIntoViewIfNeeded();
    await expect(about).toBeInViewport();
    expect(await aside.evaluate((element) => element.scrollWidth - element.clientWidth)).toBe(0);
  });

  test('Source ↗ asks the host to open the page of the picture’s source by its id', async ({
    page,
  }) => {
    await openApp(page, ready);
    const library = await openLibrary(page, /^Upscale photos/);
    await library.getByRole('button', { name: /^HAT-S ×4/ }).click();
    await library.getByRole('button', { name: 'About this picture' }).click();
    await expect(library.getByText('Mateusz Konieczny · CC0-1.0')).toBeVisible();
    await library.getByRole('button', { name: 'Source ↗' }).click();
    const calls = await hostCalls(page, 'open_example_source');
    expect(calls).toHaveLength(1);
    expect(calls[0].args).toEqual({ sourceId: 'clothes-line' });
  });

  test('Tab reaches the switch, About this picture and Source ↗ in that order', async ({
    page,
  }) => {
    await openApp(page, ready);
    const library = await openLibrary(page, /^Upscale photos/);
    await library.getByRole('button', { name: /^HAT-S ×4/ }).click();
    await library.getByRole('button', { name: 'About this picture' }).click();
    const group = library.getByRole('radiogroup', { name: 'Example picture' });
    await group.getByRole('radio', { name: 'Small' }).focus();
    const order: string[] = [];
    for (let step = 0; step < 2; step += 1) {
      await page.keyboard.press('Tab');
      order.push(
        await page.evaluate(() => (document.activeElement as HTMLElement).textContent ?? ''),
      );
    }
    expect(order).toEqual(['About this picture', 'Source ↗']);
    // Left and Right move through the three segments and stop at the ends.
    await group.getByRole('radio', { name: 'Small' }).focus();
    await page.keyboard.press('ArrowRight');
    await expect(group.getByRole('radio', { name: 'Large' })).toBeFocused();
    await page.keyboard.press('ArrowRight');
    await expect(group.getByRole('radio', { name: 'Large' })).toBeFocused();
    await expect(group.getByRole('radio', { name: 'Large' })).toHaveAttribute(
      'aria-checked',
      'true',
    );
  });

  test('SeedVR2, FlashVSR and Mage show their pictures, an audio model shows none, nothing broken', async ({
    page,
  }) => {
    await openApp(page, ready);
    const library = await openLibrary(page, /^Video/);
    await library.getByRole('button', { name: /^SeedVR2-3B/ }).click();
    await library
      .getByRole('list', { name: 'Sizes of this model' })
      .getByRole('button', { name: /^Full detail/ })
      .click();
    await expect(library.getByRole('heading', { name: 'SeedVR2-3B' })).toBeVisible();
    await expect(library.locator('.example-frame img.example-after-img')).toHaveAttribute(
      'src',
      /seedvr2-3b-after/,
    );
    await expect(library.getByRole('button', { name: 'About this picture' })).toBeVisible();
    await library.getByRole('button', { name: /^FlashVSR/ }).click();
    await expect(library.locator('.example-frame img.example-after-img')).toHaveAttribute(
      'src',
      /flashvsr-v11-after/,
    );
    // Mage Flow Edit Turbo's picture was made on the CPU, where it runs everywhere; audio has none.
    await library.getByRole('button', { name: /^Edit with a prompt/ }).click();
    await library.getByRole('button', { name: /^Mage-Flow-Edit-Turbo/ }).click();
    await expect(library.getByRole('heading', { name: /^Mage-Flow-Edit-Turbo/ })).toBeVisible();
    await expect(library.locator('.example-frame img.example-after-img')).toHaveAttribute(
      'src',
      /mage-flow-edit-turbo-q6-k-after/,
    );
    await library.getByRole('button', { name: /^Audio/ }).click();
    await library.getByLabel('Models').getByRole('button').first().click();
    await expect(library.locator('.example-frame')).toHaveCount(0);
    await expect(library.getByRole('button', { name: 'About this picture' })).toHaveCount(0);
    // No broken image anywhere in the library.
    const broken = await library.evaluate(
      (root) =>
        [...root.querySelectorAll('img')].filter((img) => img.complete && !img.naturalWidth).length,
    );
    expect(broken).toBe(0);
  });
});

test.describe('Model library times and sizes', () => {
  const openLibrary = async (page: Page, group: RegExp) => {
    await emit(page, 'native-menu-action', 'view.models');
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library.getByRole('button', { name: group }).click();
    return library;
  };

  test('the photos list shows a measured, an estimated and no time in the middle column, and no meters', async ({
    page,
  }) => {
    await openApp(page, photoTimes);
    const library = await openLibrary(page, /^Upscale photos/);
    const measured = library.getByRole('button', { name: /^RealPLKSR ×4 NomosWebPhoto/ });
    await expect(measured.locator('.time b')).toHaveText('≈ 25 s');
    await expect(measured.locator('.time span').first()).toHaveText('measured');
    const estimated = library.getByRole('button', { name: /^HAT-L ×4 ImageNet/ });
    await expect(estimated.locator('.time b')).toHaveText('≈ 2 min');
    await expect(estimated.locator('.time span').first()).toHaveText('estimate');
    const none = library.getByRole('button', { name: /^SwinIR ×4 Real/ });
    await expect(none.locator('.time')).toHaveText('');
    await expect(library.locator('.list-head').first()).toContainText('Times for a 1 MP photo');
    await expect(library.locator('.meter, .meters, .dots')).toHaveCount(0);
    // The cell is the middle one of three columns.
    const columns = await measured.evaluate(
      (row) => getComputedStyle(row).gridTemplateColumns.split(' ').length,
    );
    expect(columns).toBe(3);
    const [name, time, size] = await measured.evaluate((row) =>
      [...row.children].map((child) => child.getBoundingClientRect().left),
    );
    expect(name).toBeLessThan(time);
    expect(time).toBeLessThan(size);
  });

  test('a library with no weights and no speeds has empty cells and an empty head', async ({
    page,
  }) => {
    await openApp(page, { ...ready, relativeTime: {} });
    const library = await openLibrary(page, /^Upscale photos/);
    await expect(library.locator('.list-head').first()).toHaveText('Upscale photos');
    for (const cell of await library
      .getByLabel('Models')
      .locator('.row')
      .filter({ hasNotText: 'Labs' })
      .locator('.time')
      .all())
      await expect(cell).toHaveText('');
    await expect(library.getByLabel('Models')).not.toContainText(/Quality|Speed/);
  });

  test('the video row shows the time of its own jobs, per frame', async ({ page }) => {
    await openApp(page, {
      ...ready,
      videoEngines: ['spandrel_image', 'flashvsr'],
      modelSpeeds: {
        runs: [
          {
            model_id: 'flashvsr_v11',
            unit: 'frame',
            seconds: 1.4,
            detail: { width: 480, height: 270, target_resolution: 1080 },
          },
        ],
      },
    });
    const library = await openLibrary(page, /^Video/);
    const row = library.getByRole('button', { name: /^FlashVSR v1\.1/ });
    await expect(row.locator('.time b')).toHaveText('≈ 1.4 s');
    await expect(row.locator('.time span').first()).toHaveText('per frame · measured');
    await row.click();
    await expect(library.getByLabel('Model details')).toContainText(
      'per frame · 480 × 270 to 1080p',
    );
  });

  test('the details show the whole time line, rough estimate included (GUI round 2, #20)', async ({
    page,
  }) => {
    await openApp(page, { ...ready, videoEngines: ['spandrel_image', 'flashvsr'] });
    const library = await openLibrary(page, /^Video/);
    await library.getByRole('button', { name: /^FlashVSR v1\.1/ }).click();
    const fact = library
      .getByLabel('Model details')
      .locator('.facts > div')
      .filter({ has: page.locator('dt', { hasText: 'Time here' }) });
    const line = fact.locator('dd small');
    await expect(line).toHaveText('1080p target · per frame · rough estimate');
    // It wraps inside its cell instead of losing "rough estimate" to an ellipsis.
    const fits = await line.evaluate((small) => {
      const cell = small.closest('dd')!.getBoundingClientRect();
      const box = small.getBoundingClientRect();
      return small.scrollWidth <= small.clientWidth && box.right <= cell.right + 0.5;
    });
    expect(fits).toBe(true);
  });

  test('Tab goes from the switch to About this picture, the size controls, then the license link', async ({
    page,
  }) => {
    await openApp(page, { ...ready, relativeTime: {} });
    const library = await openLibrary(page, /^Upscale photos/);
    await library.getByRole('button', { name: /^HAT-S ×4/ }).click();
    const group = library.getByRole('radiogroup', { name: 'Example picture' });
    await group.getByRole('radio', { name: 'Small' }).focus();
    const order: string[] = [];
    for (let step = 0; step < 8; step += 1) {
      await page.keyboard.press('Tab');
      const label = await page.evaluate(() => {
        const element = document.activeElement as HTMLElement;
        return element.getAttribute('aria-label') ?? element.textContent ?? '';
      });
      order.push(label);
      if (label === 'Apache-2.0 ↗') break;
    }
    expect(order[0]).toBe('About this picture');
    expect(order[order.length - 1]).toBe('Apache-2.0 ↗');
    const sizeLabels = order.filter((label) => /^(Small|Large), HAT-/.test(label));
    expect(sizeLabels).toHaveLength(2);
    expect(sizeLabels[0]).toMatch(/^Small, HAT-S ×4, (?:Download )?81 MB, .*shown$/);
    expect(sizeLabels[1]).toMatch(/^Large, HAT-L ×4 ImageNet, (?:Download )?166 MB/);
    // Enter selects the other size.
    await page.keyboard.press('Shift+Tab');
    await page.keyboard.press('Enter');
    await expect(library.getByLabel('Model details').getByRole('heading')).toHaveText(
      'HAT-L ×4 ImageNet',
    );
  });

  test('no row text reaches into the time cell, and the title block keeps its height', async ({
    page,
  }) => {
    await openApp(page, photoTimes);
    const library = await openLibrary(page, /^Upscale photos/);
    const overlaps = await library.getByLabel('Models').evaluate((list) => {
      const found: string[] = [];
      for (const row of list.querySelectorAll('.row')) {
        const time = row.querySelector('.time')?.getBoundingClientRect();
        if (!time) continue;
        for (const part of row.querySelectorAll('.name, .role, .row-fit, .pills')) {
          const box = part.getBoundingClientRect();
          if (box.right > time.left + 0.5)
            found.push(`${row.textContent?.slice(0, 20)}: ${part.className}`);
        }
      }
      return found;
    });
    expect(overlaps).toEqual([]);
    // The name and the role take one line each, so the picture stays in one place.
    const frame = library.locator('.example-frame');
    await library.getByRole('button', { name: /^RealPLKSR ×4 NomosWebPhoto/ }).click();
    const first = await frame.boundingBox();
    await library.getByRole('button', { name: /^DAT2 ×4 RealWebPhoto v4/ }).click();
    expect((await frame.boundingBox())?.y).toBe(first?.y);
    const role = library.locator('.detail .title-block .role');
    expect(await role.evaluate((node) => node.getBoundingClientRect().height)).toBeLessThan(20);
  });
});

test.describe('Coming soon models', () => {
  const COMING_SOON_TIP =
    'These models are still being trained or tested. Each one ships in an update when it does better than what LocalSR uses today in a blind test. Until then LocalSR works as it does now.';

  test('a coming-soon model can be read but not downloaded', async ({ page }) => {
    await openApp(page, {
      ...ready,
      expectedSizeBytes: { localsr_colour_v2: 240_000_000 },
    });
    await showPane(page, 'enhance');
    await openUpscalerLibrary(page);
    const library = page.getByRole('dialog', { name: 'Model library' });

    // Never in For this job.
    await expect(library.getByRole('button', { name: /^For this job/ })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    await expect(library.getByLabel('Models').locator('.row.soon')).toHaveCount(0);

    await library.getByRole('button', { name: /^Fix noise, blur, JPEG, colour/ }).click();
    const list = library.getByLabel('Models');
    const soonHead = list.locator('.list-head', { hasText: 'Coming soon' });
    await expect(soonHead).toBeVisible();

    await soonHead.getByRole('button', { name: 'About Coming soon' }).click();
    const tip = page.getByRole('tooltip').filter({ visible: true });
    await expect(tip).toHaveText(COMING_SOON_TIP);
    await page.keyboard.press('Escape');
    await expect(tip).toHaveCount(0);

    const fixToggle = soonHead.getByRole('button', { name: /^Coming soon/ });
    await expect(fixToggle).toHaveAttribute('aria-expanded', 'false');
    await fixToggle.click();
    await expect(fixToggle).toHaveAttribute('aria-expanded', 'true');

    const row = list.getByRole('button', { name: 'LocalSR Colour v2, coming soon' });
    await row.scrollIntoViewIfNeeded();
    await expect(row).toContainText('Coming soon');
    await expect(row.locator('.pill.soon')).toHaveCount(0);
    await expect(row.locator('.pills .pill')).toHaveText('PolyForm-Shield-1.0.0');
    await expect(row.locator('.time')).toHaveCount(0);

    // Click and keyboard selection both open the stand-in details pane with no download/use button.
    await row.click();
    const detail = library.getByLabel('Model details');
    await expect(detail.getByRole('heading', { name: 'LocalSR Colour v2' })).toBeVisible();
    await expect(detail.locator('.title-line .pill.soon')).toHaveText('Soon');
    await expect(detail.getByText('Status')).toBeVisible();
    await expect(detail.getByText('Coming soon')).toBeVisible();
    await expect(detail.getByText('about 240 MB')).toBeVisible();
    await expect(detail.getByText('PolyForm-Shield-1.0.0')).toBeVisible();
    await expect(detail.getByText('By')).toBeVisible();
    await expect(detail.getByRole('button', { name: /^Download/ })).toHaveCount(0);
    await expect(detail.getByRole('button', { name: 'Use for this job' })).toHaveCount(0);
    await expect(detail.getByRole('button', { name: 'Try on this photo' })).toHaveCount(0);

    await detail.getByRole('button', { name: 'About Status' }).click();
    await expect(page.getByRole('tooltip').filter({ visible: true })).toHaveText(COMING_SOON_TIP);
    await page.keyboard.press('Escape');

    // Keyboard Enter/Space on another stand-in selects it.
    const astro = list.getByRole('button', { name: 'LocalSR Astro Deconvolution, coming soon' });
    await astro.focus();
    await page.keyboard.press('Enter');
    await expect(
      detail.getByRole('heading', { name: 'LocalSR Astro Deconvolution' }),
    ).toBeVisible();
    await expect(detail.getByText('Size')).toHaveCount(0);

    // Stand-ins appear under Coming soon in every catalog group, never in Installed or Your own file.
    for (const group of [
      /^Upscale photos/,
      /^Illustration/,
      /^Video \(Labs\)/,
      /^Audio/,
      /^Edit with a prompt/,
    ]) {
      await library.getByRole('button', { name: group }).click();
      const head = list.locator('.list-head', { hasText: 'Coming soon' });
      await expect(head).toBeVisible();
      const groupToggle = head.getByRole('button', { name: /^Coming soon/ });
      if ((await groupToggle.getAttribute('aria-expanded')) === 'false') {
        await groupToggle.click();
      }
      expect(await list.locator('.row.soon').count()).toBeGreaterThan(0);
    }
    for (const group of [/^Installed/, /^Your own file/]) {
      await library.getByRole('button', { name: group }).click();
      await expect(list.locator('.row.soon')).toHaveCount(0);
    }
  });

  test('coming-soon library @visual', async ({ page }) => {
    await openApp(page, {
      ...ready,
      expectedSizeBytes: { localsr_colour_v2: 240_000_000 },
    });
    await emit(page, 'native-menu-action', 'view.models');
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library.getByRole('button', { name: /^Fix noise, blur, JPEG, colour/ }).click();
    const soonToggle = library.getByLabel('Models').getByRole('button', { name: /^Coming soon/ });
    if ((await soonToggle.getAttribute('aria-expanded')) === 'false') {
      await soonToggle.click();
    }
    const row = library.getByRole('button', { name: 'LocalSR Colour v2, coming soon' });
    await row.scrollIntoViewIfNeeded();
    await row.click();
    await expect(
      library.getByLabel('Model details').getByRole('heading', { name: 'LocalSR Colour v2' }),
    ).toBeVisible();
    await page.mouse.move(0, 0);
    await page.evaluate(async () => {
      await document.fonts.ready;
      await Promise.all([...document.images].map((img) => img.decode().catch(() => {})));
    });
    await expect(page).toHaveScreenshot('library-coming-soon.png');
  });
});

test.describe('Library wording W-03', () => {
  test('shows PolyForm Shield commercial-use note, Faces finder size, and enables too-heavy download', async ({
    page,
  }) => {
    await openApp(page, {
      ...ready,
      installed: [...(ready.installed ?? []), 'localsr_faces_x1'],
    });
    await emit(page, 'native-menu-action', 'view.models');
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library.getByRole('button', { name: /^Installed/ }).click();
    await library.getByRole('button', { name: /^LocalSR Faces/ }).click();

    const detail = library.getByLabel('Model details');
    await expect(detail.getByText('69 MB + 3.8 MB face finder')).toBeVisible();
    await expect(
      detail.getByText('Allowed, except in a product that competes with LocalSR'),
    ).toBeVisible();
    await detail.getByRole('button', { name: 'About Commercial use' }).click();
    await expect(page.getByRole('tooltip').filter({ visible: true })).toHaveText(
      'PolyForm Shield lets you use the model and what it makes, also for paid work. It does not allow building a competing upscaler or restorer with it.',
    );
    await page.keyboard.press('Escape');
    expect(await detail.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true);

    // Too-heavy model size: Download stays enabled with explanatory title, Use stays disabled.
    await openApp(page, { ...ready, memoryGb: 1 });
    await showPane(page, 'enhance');
    await openUpscalerLibrary(page);
    const heavyLibrary = page.getByRole('dialog', { name: 'Model library' });
    await heavyLibrary.getByRole('button', { name: /^HAT-L ×4 ImageNet/ }).click();
    const heavyDetail = heavyLibrary.getByLabel('Model details');
    const dlBtn = heavyDetail.getByRole('button', { name: 'Download 166 MB', exact: true });
    await expect(dlBtn).toBeEnabled();
    await expect(dlBtn).toHaveAttribute(
      'title',
      'Too heavy for this computer. You can still download it, for example to move it to another one.',
    );
    await expect(heavyDetail.getByRole('button', { name: 'Use for this job' })).toBeDisabled();
  });
});
