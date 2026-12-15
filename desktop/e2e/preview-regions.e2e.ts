import { expect, test, type Locator } from '@playwright/test';
import { openApp, showPane } from './app';
import { hostCalls, refuseOnce } from './fake-host';
import { ready } from './fixtures';

async function box(locator: Locator) {
  const rect = await locator.boundingBox();
  if (!rect) throw new Error('missing element');
  return rect;
}

test.describe('main preview zoom detail', () => {
  test('requests and draws aligned full-resolution crops for both sides when zoomed into the split', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1380, height: 860 });
    await openApp(page, {
      ...ready,
      photos: 1,
      pairs: true,
      finished: true,
      features: ['image_multi_fix', 'video_interpolation', 'compare_regions', 'preview_regions'],
      outputs: {
        1: [
          { id: 'span', label: 'SPAN ×4', quality: 'Quick', seconds: 9 },
          { id: 'hat', label: 'HAT-S ×4', quality: 'Best', seconds: 42 },
        ],
      },
    });
    await showPane(page, 'preview');
    await expect(page.locator('.result-image')).toBeVisible();
    await page.evaluate(async () => {
      await Promise.all([...document.images].map((image) => image.decode().catch(() => {})));
    });

    // At Fit zoom, no region crop is requested or drawn.
    expect(await hostCalls(page, 'request_preview_regions')).toHaveLength(0);
    await expect(page.locator('.region-image')).toHaveCount(0);

    // Zoom past the preview's 1600 px width (e.g. 400% -> ~3100 px on stage).
    const plus = page.getByRole('button', { name: 'Zoom in' });
    for (let i = 0; i < 6; i++) {
      await plus.click({ force: true });
    }

    await expect
      .poll(async () => (await hostCalls(page, 'request_preview_regions')).length)
      .toBeGreaterThan(0);

    const lastCall = (await hostCalls(page, 'request_preview_regions')).at(-1)?.args as {
      regions: { original: unknown; showing: unknown; against: unknown };
    };
    expect(lastCall.regions.original).toBeTruthy();
    expect(lastCall.regions.showing).toBeTruthy();
    expect(lastCall.regions.against).toBeNull();

    // Both Original (.source-image) and Showing (.result-image inside .region-overlay) draw crops.
    const crops = page.locator('.image-stage .region-image');
    await expect(crops).toHaveCount(2);
    const originalCrop = crops.nth(0);
    const showingCrop = crops.nth(1);
    await expect(originalCrop).toHaveAttribute('src', /^data:image\//);
    await expect(showingCrop).toHaveAttribute('src', /^data:image\//);

    // Both crops cover the same aligned region within one source pixel of integer rounding,
    // and the showing crop overlay shares the divider clip-path with .result-image.
    const origBox = await box(originalCrop);
    const showBox = await box(showingCrop);
    for (const key of ['x', 'y', 'width', 'height'] as const) {
      expect(Math.abs(showBox[key] - origBox[key])).toBeLessThanOrEqual(3);
    }
    const resultClip = await page
      .locator('.result-image')
      .evaluate((el) => getComputedStyle(el).clipPath);
    const overlayClip = await showingCrop
      .locator('..')
      .evaluate((el) => getComputedStyle(el).clipPath);
    expect(overlayClip).toBe(resultClip);

    // Zooming back to Fit clears the crops.
    await page.getByRole('button', { name: 'Fit', exact: true }).click({ force: true });
    await expect(page.locator('.region-image')).toHaveCount(0);
  });

  test('zooming into an original before any result draws its full-resolution crop (#230)', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1380, height: 860 });
    await openApp(page, {
      ...ready,
      photos: 1,
      features: ['image_multi_fix', 'video_interpolation', 'compare_regions', 'preview_regions'],
    });
    await showPane(page, 'preview');
    await expect(page.locator('.source-image')).toBeVisible();
    await page.evaluate(async () => {
      await Promise.all([...document.images].map((image) => image.decode().catch(() => {})));
    });
    expect(await hostCalls(page, 'request_preview_regions')).toHaveLength(0);

    const plus = page.getByRole('button', { name: 'Zoom in' });
    for (let i = 0; i < 6; i++) {
      await plus.click({ force: true });
    }

    await expect
      .poll(async () => (await hostCalls(page, 'request_preview_regions')).length)
      .toBeGreaterThan(0);
    const lastCall = (await hostCalls(page, 'request_preview_regions')).at(-1)?.args as {
      regions: { original: unknown; showing: unknown; against: unknown };
    };
    expect(lastCall.regions.original).toBeTruthy();
    await expect(page.locator('.image-stage .region-image')).toHaveCount(1);
    await expect(page.locator('.image-stage .region-image')).toHaveAttribute(
      'src',
      /^data:image\//,
    );
  });

  test('a refused crop request is tried again, so the zoom still sharpens (#230)', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1380, height: 860 });
    await openApp(page, {
      ...ready,
      photos: 1,
      features: ['image_multi_fix', 'video_interpolation', 'compare_regions', 'preview_regions'],
    });
    await showPane(page, 'preview');
    await expect(page.locator('.source-image')).toBeVisible();
    // On Windows the host could refuse a crop (a file still in use) and the zoom stayed soft.
    await refuseOnce(page, 'request_preview_regions', 'The process cannot access the file');

    const plus = page.getByRole('button', { name: 'Zoom in' });
    for (let i = 0; i < 6; i++) {
      await plus.click({ force: true });
    }

    await expect
      .poll(async () => (await hostCalls(page, 'request_preview_regions')).length)
      .toBe(2);
    await expect(page.locator('.image-stage .region-image')).toHaveCount(1);
  });

  test('find a date stamp, paint over it, preview the fill', async ({ page }) => {
    await page.setViewportSize({ width: 1380, height: 860 });
    await openApp(page, {
      ...ready,
      photos: 1,
      features: [
        'image_multi_fix',
        'stage_params_and_masks',
        'image_remove_objects',
        'image_remove_objects_model',
        'text_detect',
        'remove_find',
        'patch_preview',
        'patch_remove',
      ],
      stamps: {
        regions: [{ kind: 'date', corners: [120, 920, 280, 920, 280, 960, 120, 960] }],
      },
    });
    await showPane(page, 'enhance');
    await page.getByRole('checkbox', { name: 'Remove objects', exact: true }).check();
    const bar = page.getByRole('toolbar', { name: 'Remove objects' });
    await expect(bar).toBeVisible();

    await bar.getByRole('button', { name: 'Find…' }).click();
    const pop = page.getByRole('group', { name: 'Find on this photo' });
    await expect(pop).toBeVisible();
    await pop.getByRole('button', { name: /^(Download .+ and find|Find)$/ }).click();

    await expect(pop.getByText('1 date stamp')).toBeVisible();
    await expect(page.locator('.found-region-outline')).toHaveCount(1);

    await pop.getByRole('button', { name: 'Paint over these' }).click();
    await expect(pop).toHaveCount(0);
    await expect(page.locator('.found-region-outline')).toHaveCount(0);
    await expect(page.locator('svg.mask-paint mask path')).toHaveCount(1);

    await bar.getByRole('button', { name: 'Preview' }).click();
    await expect(bar).toHaveCount(0);
    await expect(page.locator('.patch-frame')).toBeVisible();
  });
});
