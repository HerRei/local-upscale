import { expect, test, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import { emit, hostCalls, type Scenario } from './fake-host';
import { editBatch, ready, scratched } from './fixtures';

// The window side of the edit queue (EQ-1 to EQ-7): the panel stays open while jobs run, the
// button adds to the queue for every task, rows carry one line per job, and the names come
// from the running job. EQW_SHOTS names a folder for the Light and Dark pictures.

const SHOTS = process.env.EQW_SHOTS;
async function look(page: Page, name: string) {
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png` });
}

const bar = (page: Page) => page.locator('.status-bar');
const rows = (page: Page) => page.locator('.media-list .media-row');
const lines = (page: Page, n: number) => rows(page).nth(n).locator('.queue-state');

/** `editBatch` with photo 1 running as an upscale job, in the given appearance. */
const editWhileUpscaleRuns = (appearance: 'light' | 'dark'): Scenario => ({
  ...editBatch,
  running: true,
  jobPhotos: 1,
  rows: { 1: { status: 'running', progress: 40 } },
  jobKind: 'upscale',
  jobModelName: 'RealPLKSR Photo',
  settings: { ...editBatch.settings, appearance },
});

async function openEdit(page: Page, scenario: Scenario): Promise<void> {
  await openApp(page, scenario);
  await showPane(page, 'enhance');
  const notNow = page.getByRole('button', { name: 'Not now' });
  if (await notNow.isVisible()) await notNow.click();
}

const sentEdits = (page: Page) =>
  hostCalls(page, 'start_edit').then((calls) =>
    calls.map((call) => (call.args as { input: { media_ids: string[]; prompt: string } }).input),
  );

for (const appearance of ['light', 'dark'] as const) {
  test(`upscale running, add two edits of the same photo, a duplicate is refused (${appearance})`, async ({
    page,
  }) => {
    await openEdit(page, editWhileUpscaleRuns(appearance));
    await expect(page.getByText('Locked while running')).toHaveCount(0);
    const instruction = page.getByLabel('What to change', { exact: true });
    await instruction.fill('Remove the cable on the left');
    const addOne = bar(page).getByRole('button', { name: 'Add this one' });
    await expect(bar(page).getByRole('button', { name: 'Add all 12' })).toBeEnabled();
    await expect(addOne).toBeEnabled();
    await look(page, `eq2-button-running-${appearance}`);
    await addOne.click();
    await expect.poll(async () => (await sentEdits(page)).length).toBe(1);
    expect((await sentEdits(page))[0].media_ids).toEqual(['photo-1']);
    // The same edit twice is offered once.
    await expect(addOne).toBeDisabled();
    await expect(addOne).toHaveAttribute('title', 'This edit is already in the queue.');
    await instruction.fill('Make the sky warmer');
    await expect(addOne).toBeEnabled();
    await addOne.click();
    await expect.poll(async () => (await sentEdits(page)).length).toBe(2);
    await showPane(page, 'media');
    await expect(lines(page, 0)).toHaveText([
      'Running · 40%',
      'Waiting · 1 of 2 · Edit "Remove the cable on the left"',
      'Waiting · 2 of 2 · Edit "Make the sky warmer"',
    ]);
    // Adding moved neither the view's tab nor the selected photo.
    await expect(rows(page).nth(0).locator('.media-select')).toHaveAttribute(
      'aria-current',
      'true',
    );
    await look(page, `eq3-mixed-rows-${appearance}`);
  });

  test(`the status names the running job, not the panel (${appearance})`, async ({ page }) => {
    await openEdit(page, {
      ...ready,
      photos: 3,
      running: true,
      jobKind: 'edit',
      jobLabel: 'Warmer sky',
      settings: { ...ready.settings, appearance },
    });
    await expect(bar(page).locator('.status-detail')).toContainText('Edit "Warmer sky"');
    await expect(bar(page).locator('.status-detail')).not.toContainText('Upscale');
    await look(page, `eq6-labels-${appearance}`);
  });

  test(`paint is closed on the photo being processed, open on another (${appearance})`, async ({
    page,
  }) => {
    await openApp(page, {
      ...scratched,
      photos: 2,
      running: true,
      jobPhotos: 1,
      settings: {
        ...scratched.settings,
        step_stages: [{ step: 'repair' }],
        appearance,
      },
    });
    await showPane(page, 'enhance');
    const paint = page.locator('.fix-value[data-paints="repair"]');
    await expect(paint).toBeDisabled();
    await expect(paint).toHaveAttribute(
      'title',
      'This photo is being processed. Paint on it when it is done.',
    );
    await look(page, `r2-5-paint-closed-${appearance}`);
    await showPane(page, 'media');
    await rows(page).nth(1).locator('.media-select').click();
    await showPane(page, 'enhance');
    await expect(paint).toBeEnabled();
  });

  test(`the library keeps a model a job in the queue uses (${appearance})`, async ({ page }) => {
    await openApp(page, {
      ...ready,
      photos: 3,
      running: true,
      modelsInQueue: ['localsr_quick_x4_v1'],
      settings: { ...ready.settings, appearance },
    });
    await emit(page, 'native-menu-action', 'view.models');
    const library = page.getByRole('dialog', { name: 'Model library' });
    await library.getByRole('button', { name: /^Installed/ }).click();
    const remove = library.getByRole('button', { name: 'Remove LocalSR Photo S' });
    await expect(remove).toBeDisabled();
    await expect(remove).toHaveAttribute('title', 'A job in the queue uses this model.');
    await look(page, `r2-6-library-in-queue-${appearance}`);
  });

  test(`the Edit panel shows no free-memory note while a job runs (${appearance})`, async ({
    page,
  }) => {
    await openEdit(page, editWhileUpscaleRuns(appearance));
    await page.getByLabel('What to change', { exact: true }).fill('Make the sky warmer');
    await expect(page.locator('.enhance-pane')).not.toContainText('free right now');
    await look(page, `eq7-notes-${appearance}`);
  });
}

test('the panel stays open while a job runs and a change is saved', async ({ page }) => {
  await openApp(page, { ...ready, photos: 3, running: true });
  await showPane(page, 'enhance');
  await expect(page.getByText('Locked while running')).toHaveCount(0);
  await expect(page.getByRole('group', { name: 'Processing settings' })).toBeEnabled();
  const before = (await hostCalls(page, 'save_settings')).length;
  await page.getByRole('button', { name: /^Best/ }).click();
  await expect
    .poll(async () => (await hostCalls(page, 'save_settings')).length)
    .toBeGreaterThan(before);
});

test('the Add button keeps the bar its width when a setting changes', async ({ page }) => {
  await openEdit(page, editWhileUpscaleRuns('dark'));
  const add = bar(page).getByRole('button', { name: 'Add all 12' });
  const width = (await add.boundingBox())!.width;
  await page.getByLabel('What to change', { exact: true }).fill('A');
  expect((await add.boundingBox())!.width).toBe(width);
});

for (const appearance of ['light', 'dark'] as const) {
  test(`a photo is added again with another setting while a job runs (${appearance})`, async ({
    page,
  }) => {
    await openApp(page, {
      ...ready,
      photos: 3,
      running: true,
      jobPhotos: 1,
      selected: 2,
      settings: { ...ready.settings, appearance },
    });
    await showPane(page, 'enhance');
    const addOne = bar(page).getByRole('button', { name: 'Add this one' });
    await addOne.click();
    await expect.poll(async () => (await hostCalls(page, 'start_jobs')).length).toBe(1);
    // The same photo with the same settings is offered once.
    await expect(addOne).toBeDisabled();
    await expect(addOne).toHaveAttribute(
      'title',
      'This file is already in the queue with these settings.',
    );
    await page.getByRole('radio', { name: '2×', exact: true }).click();
    await expect(addOne).toBeEnabled();
    await addOne.click();
    await expect.poll(async () => (await hostCalls(page, 'start_jobs')).length).toBe(2);
    const sent = (await hostCalls(page, 'start_jobs')).map(
      (call) => (call.args as { input: { media_ids: string[] } }).input.media_ids,
    );
    expect(sent).toEqual([['photo-2'], ['photo-2']]);
    await showPane(page, 'media');
    await expect(lines(page, 1)).toHaveCount(2);
    await look(page, `r2-1-second-setting-rows-${appearance}`);
  });
}
