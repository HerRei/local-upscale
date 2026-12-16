import { expect, test } from '@playwright/test';
import { openApp, showPane } from './app';
import { dropFiles, hostCalls } from './fake-host';
import { ready, withOutputs } from './fixtures';

test.describe('when images leave the list', () => {
  test('their Compare picks go with them and the host is told', async ({ page }) => {
    await openApp(page, withOutputs);
    await showPane(page, 'media');
    const mediaTabs = page.getByRole('tablist', { name: 'Media' });
    await mediaTabs.getByRole('tab', { name: /^Outputs/ }).click();
    await page.getByRole('checkbox', { name: 'Original, Alpine lake 1.jpg' }).check();
    await page.getByRole('checkbox', { name: 'SPAN ×4, Alpine lake 2.jpg' }).check();
    await page.getByRole('button', { name: 'Compare these 2' }).click();
    const chips = page.getByRole('list', { name: 'Compared items' }).getByRole('listitem');
    await expect(chips).toHaveCount(2);
    await mediaTabs.getByRole('tab', { name: 'Inputs' }).click();
    await page.getByRole('button', { name: 'Remove Alpine lake 2.jpg' }).click();
    await expect(page.getByRole('button', { name: /^Alpine lake 2\.jpg/ })).toHaveCount(0);
    // One pick is left: Compare closes and the Compare tab disables.
    const mainTabs = page.getByRole('tablist', { name: 'Main pane' });
    await expect(mainTabs.getByRole('tab', { name: 'Preview' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    await expect(mainTabs.getByRole('tab', { name: 'Compare' })).toBeDisabled();
    await expect(chips).toHaveCount(0);
    const asked = await hostCalls(page, 'request_compare');
    expect(JSON.stringify(asked.at(-1)?.args)).not.toContain('photo-2');
  });

  test('Clear leaves no picks behind', async ({ page }) => {
    await openApp(page, withOutputs);
    await showPane(page, 'media');
    const mediaTabs = page.getByRole('tablist', { name: 'Media' });
    await mediaTabs.getByRole('tab', { name: /^Outputs/ }).click();
    await page.getByRole('checkbox', { name: 'Original, Alpine lake 1.jpg' }).check();
    await page.getByRole('checkbox', { name: 'SPAN ×4, Alpine lake 2.jpg' }).check();
    await mediaTabs.getByRole('tab', { name: 'Inputs' }).click();
    await page.getByRole('button', { name: 'More media actions' }).click();
    await page.getByRole('menuitem', { name: 'Clear', exact: true }).click();
    await page.getByRole('dialog').getByRole('button', { name: 'Clear', exact: true }).click();
    await expect(page.getByText('No files yet')).toBeVisible();
    await expect(
      page.getByRole('tablist', { name: 'Main pane' }).getByRole('tab', { name: 'Compare' }),
    ).toBeDisabled();
  });
});

test('Remove by keyboard leaves the focus in the list', async ({ page }) => {
  await openApp(page, { ...withOutputs, photos: 3 });
  await showPane(page, 'media');
  await page.getByRole('button', { name: 'Remove Alpine lake 2.jpg' }).focus();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('button', { name: /^Alpine lake 2\.jpg/ })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Remove Alpine lake 3.jpg' })).toBeFocused();
});

test('add during a run, queue it, drag it to the front of the waiting rows', async ({ page }) => {
  await openApp(page, {
    ...ready,
    photos: 3,
    running: true,
    rows: {
      1: { status: 'running', progress: 35 },
      2: { status: 'queued' },
      3: { status: 'queued' },
    },
  });
  await showPane(page, 'media');
  const mediaList = page.locator('.media-list');
  const rows = mediaList.locator('.media-row');
  await expect(rows).toHaveCount(3);
  const beforeScrollTop = await mediaList.evaluate((el) => el.scrollTop);
  const beforeTops = await rows.evaluateAll((els) => els.map((el) => el.getBoundingClientRect().y));

  // Dropping a file mid-run never jumps or moves existing rows, and queues nothing by itself.
  await dropFiles(page, ['/fixture/Tram.jpg']);
  await expect(rows).toHaveCount(4);
  expect(await mediaList.evaluate((el) => el.scrollTop)).toBe(beforeScrollTop);
  const afterTops = await rows.evaluateAll((els) =>
    els.slice(0, 3).map((el) => el.getBoundingClientRect().y),
  );
  expect(afterTops).toEqual(beforeTops);
  expect(await hostCalls(page, 'start_jobs')).toHaveLength(0);
  await expect(rows.nth(3).locator('.queue-state')).toHaveText('Not in the queue');

  // Pressing Add 1 to queue queues it behind the waiting rows with append: true.
  const addBtn = page.getByRole('button', { name: 'Add 1 to queue' });
  await expect(addBtn).toBeEnabled();
  await addBtn.click();
  await expect.poll(async () => (await hostCalls(page, 'start_jobs')).length).toBe(1);
  const startCall = (await hostCalls(page, 'start_jobs'))[0].args as {
    input: { media_ids: string[]; append?: boolean };
  };
  expect(startCall.input.append).toBe(true);
  await expect(rows.nth(3).locator('.queue-state')).toHaveText('Waiting · 3 of 3');

  // Drag Tram.jpg by its grip to the front of the waiting rows (above Alpine lake 2.jpg).
  const tramRow = rows.nth(3);
  await tramRow.hover();
  const grip = tramRow.getByRole('button', { name: 'Move Tram.jpg', exact: true });
  const gripBox = (await grip.boundingBox())!;
  const targetBox = (await rows.nth(1).boundingBox())!;
  await page.mouse.move(gripBox.x + gripBox.width / 2, gripBox.y + gripBox.height / 2);
  await page.mouse.down();
  await page.mouse.move(targetBox.x + targetBox.width / 2, targetBox.y + 4, { steps: 6 });
  await page.mouse.up();

  await expect.poll(async () => (await hostCalls(page, 'reorder_queue')).length).toBe(1);
  const reordered = (await hostCalls(page, 'reorder_queue'))[0].args as { jobIds: string[] };
  expect(reordered.jobIds[0]).toBe('job-queued-1');
  // Media list order and waiting positions follow the host's answer.
  await expect(rows.nth(1)).toContainText('Tram.jpg');
  await expect(rows.nth(1).locator('.queue-state')).toHaveText('Waiting · 1 of 3');
  await expect(rows.nth(2)).toContainText('Alpine lake 2.jpg');
  await expect(rows.nth(2).locator('.queue-state')).toHaveText('Waiting · 2 of 3');
  await expect(rows.nth(3)).toContainText('Alpine lake 3.jpg');
  await expect(rows.nth(3).locator('.queue-state')).toHaveText('Waiting · 3 of 3');
});
