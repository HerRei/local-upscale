import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { expect, test, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import { dropFiles, emit, hostCalls, installFakeHost, refuse } from './fake-host';
import { withOutputs } from './fixtures';

// The board takes Benchmark v4 results only, and lists each row's version.
const leaderboardEntries = (
  JSON.parse(
    readFileSync(
      resolve(dirname(fileURLToPath(import.meta.url)), '../src/lib/leaderboard-server-answer.json'),
      'utf8',
    ),
  ).board.entries as Record<string, unknown>[]
).map((entry) => ({ ...entry, benchmark_version: 'localsr-benchmark-v4' }));

const dialogOf = (page: Page) => page.getByRole('dialog');
const clearButton = (scope: ReturnType<typeof dialogOf>) =>
  scope.getByRole('button', { name: 'Clear', exact: true });
const openClear = async (page: Page) => {
  await page.getByRole('button', { name: 'More media actions' }).click();
  await page.getByRole('menuitem', { name: 'Clear', exact: true }).click();
};

test.describe('a failed drop while the Clear question is open', () => {
  test('cancels the question, surfaces a status-bar alert instead of an OK-only modal, and never clears media', async ({
    page,
  }) => {
    await openApp(page, withOutputs);
    await showPane(page, 'media');
    await openClear(page);
    const dialog = dialogOf(page);
    await expect(dialog).toContainText('Clear all 2 items');
    await refuse(page, 'add_media', 'The file type is not supported.');
    await dropFiles(page, ['/fixture/bad.xyz']);
    const alert = page.locator('.status-bar').getByRole('alert');
    await expect(alert).toContainText('Could not add dropped files');
    await expect(alert).toContainText('The file type is not supported.');
    await expect(dialog).toHaveCount(0);
    expect(await hostCalls(page, 'clear_media')).toHaveLength(0);
  });
});

test.describe('the Clear question', () => {
  test('is not bypassed by a menu shortcut: nothing starts behind it', async ({ page }) => {
    await openApp(page, { ...withOutputs, worker: 'ready' });
    await showPane(page, 'media');
    await openClear(page);
    await expect(dialogOf(page)).toContainText('Clear all 2 items');
    await emit(page, 'native-menu-action', 'file.start');
    await page.waitForTimeout(300);
    expect(await hostCalls(page, 'start_jobs')).toHaveLength(0);
  });

  test('tells the user in the status bar when the host refuses it after the answer', async ({
    page,
  }) => {
    await openApp(page, withOutputs);
    await showPane(page, 'media');
    await openClear(page);
    await refuse(page, 'clear_media', 'wait for the current queue to finish before changing media');
    await clearButton(dialogOf(page)).click();
    await expect(dialogOf(page)).toHaveCount(0);
    const alert = page.locator('.status-bar').getByRole('alert');
    await expect(alert).toContainText('Could not clear the list');
    await expect(alert).toContainText('wait for the current queue');
  });

  test('is cancelled by a drop so dropped files are added without being cleared', async ({
    page,
  }) => {
    await openApp(page, withOutputs);
    await showPane(page, 'media');
    await openClear(page);
    await expect(dialogOf(page)).toContainText('Clear all 2 items');
    await dropFiles(page, ['/fixture/a.jpg', '/fixture/b.jpg', '/fixture/c.jpg']);
    await expect(dialogOf(page)).toHaveCount(0);
    expect(await hostCalls(page, 'clear_media')).toHaveLength(0);
    await openClear(page);
    await expect(dialogOf(page)).toContainText('Clear all 5 items');
  });
});

test.describe('dialog keyboard behaviour', () => {
  const insideDialog = (page: Page) =>
    page.evaluate(() => Boolean(document.activeElement?.closest('[role="dialog"]')));

  test('the Details dialog takes the focus, keeps Tab inside, closes on Escape and hands the focus back', async ({
    page,
  }) => {
    await openApp(page, {
      ...withOutputs,
      worker: 'ready',
      installed: [...(withOutputs.installed ?? []), 'realesrgan_x4plus_anime_6b'],
    });
    await refuse(page, 'start_jobs', 'No GPU.');
    // Two photos: the primary starts them all.
    const start = page.getByRole('button', { name: 'Process all images 2' });
    await start.focus();
    await page.keyboard.press('Enter');
    await expect(dialogOf(page)).toHaveCount(0);
    const bar = page.locator('.status-bar');
    await expect(bar.getByRole('alert')).toContainText('Could not start');
    const detailsBtn = bar.getByRole('button', { name: 'Details', exact: true });
    await detailsBtn.focus();
    await page.keyboard.press('Enter');
    await expect(dialogOf(page)).toContainText('Could not start');
    expect(await insideDialog(page)).toBe(true);
    for (let step = 0; step < 6; step++) {
      await page.keyboard.press('Tab');
      expect(await insideDialog(page), `after Tab ${step + 1}`).toBe(true);
    }
    await page.keyboard.press('Escape');
    await expect(dialogOf(page)).toHaveCount(0);
    await expect(detailsBtn).toBeFocused();
  });

  test('the Clear question opens on Cancel and Escape answers it with Cancel', async ({ page }) => {
    await openApp(page, withOutputs);
    await showPane(page, 'media');
    await openClear(page);
    await expect(dialogOf(page).getByRole('button', { name: 'Cancel' })).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(dialogOf(page)).toHaveCount(0);
    expect(await hostCalls(page, 'clear_media')).toHaveLength(0);
  });

  test('the model library takes the focus and closes on Escape, however it was opened', async ({
    page,
  }) => {
    await openApp(page, { ...withOutputs, worker: 'ready' });
    const library = page.getByRole('dialog', { name: 'Model library' });
    await emit(page, 'native-menu-action', 'view.models');
    await expect(library).toBeVisible();
    expect(await insideDialog(page)).toBe(true);
    await page.keyboard.press('Escape');
    await expect(library).toHaveCount(0);
    await showPane(page, 'enhance');
    // The upscaler row opens the model picker popover, and All N models… opens the library.
    const change = page
      .getByRole('region', { name: 'Upscale' })
      .getByRole('button', { name: /^Upscale model,/ });
    await change.focus();
    await page.keyboard.press('Enter');
    await page
      .getByRole('group', { name: 'Upscale model options' })
      .getByRole('button', { name: /^All \d+ models…$/ })
      .click();
    await expect(library).toBeVisible();
    expect(await insideDialog(page)).toBe(true);
    await page.keyboard.press('Escape');
    await expect(library).toHaveCount(0);
    await expect(change).toBeFocused();
  });

  test('a dialog that holds the focus draws no ring around itself', async ({ page }) => {
    await openApp(page, { ...withOutputs, worker: 'ready' });
    await page.keyboard.press('Tab'); // the page is in keyboard mode, as after a Tab or Enter
    await emit(page, 'native-menu-action', 'view.models');
    const sheet = page.getByRole('dialog', { name: 'Model library' });
    await expect(sheet).toBeVisible();
    const outline = await sheet.evaluate((node) => {
      node.focus();
      const style = getComputedStyle(node);
      return `${style.outlineStyle} ${style.outlineWidth}`;
    });
    expect(outline).toMatch(/^none /);
  });

  test('About: open from the menu event, close with Esc', async ({ page }) => {
    await openApp(page, { ...withOutputs, worker: 'ready' });
    const start = page.getByRole('button', { name: 'Process all images 2' });
    await start.focus();
    await emit(page, 'native-menu-action', 'open_about');
    const about = page.getByRole('dialog', { name: 'About LocalSR' });
    await expect(about).toBeVisible();
    await expect(about.getByRole('button', { name: 'Close' })).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(about).toHaveCount(0);
    await expect(start).toBeFocused();
  });

  test('folder question: keyboard, focus return', async ({ page }) => {
    await openApp(page, {
      ...withOutputs,
      worker: 'ready',
      folderQuestion: {
        folder: '/fixture/frames',
        count: 240,
        first: 'shot_0001.png',
        last: 'shot_0240.png',
      },
    });
    await showPane(page, 'media');
    const addFolderBtn = page.getByRole('button', { name: 'Add folder…' });
    await addFolderBtn.focus();
    await page.keyboard.press('Enter');
    const dialog = dialogOf(page);
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole('heading', { name: '240 numbered pictures' })).toBeVisible();
    await expect(dialog.getByRole('button', { name: 'One sequence' })).toBeFocused();
    // Tab stays inside the dialog.
    for (let step = 0; step < 6; step += 1) {
      await page.keyboard.press('Tab');
      expect(await insideDialog(page), `after Tab ${step + 1}`).toBe(true);
    }
    // Escape cancels and returns focus to Add folder….
    await page.keyboard.press('Escape');
    await expect(dialogOf(page)).toHaveCount(0);
    await expect(addFolderBtn).toBeFocused();
    expect(await hostCalls(page, 'add_folder_as')).toHaveLength(0);

    // Re-open and press Enter to choose the primary action (One sequence).
    await page.keyboard.press('Enter');
    await expect(dialogOf(page)).toBeVisible();
    await page.keyboard.press('Enter');
    await expect(dialogOf(page)).toHaveCount(0);
    await expect(addFolderBtn).toBeFocused();
    const calls = await hostCalls(page, 'add_folder_as');
    expect(calls).toHaveLength(1);
    expect(calls[0].args).toMatchObject({
      folder: '/fixture/frames',
      mode: 'sequence',
      remember: false,
    });
  });
});

test.describe('dialog dismissal matrix (G-5d)', () => {
  const clickScrim = async (page: Page) => {
    const backdrop = page.locator('.modal-backdrop').last();
    await expect(backdrop).toBeVisible();
    await backdrop.click({ position: { x: 4, y: 4 } });
  };

  test('Settings: has × and no Done; Esc closes; scrim closes only when no field has typed input', async ({
    page,
  }) => {
    await openApp(page, {
      ...withOutputs,
      worker: 'ready',
      benchmark: 'finished',
      leaderboard: { entries: leaderboardEntries },
    });

    // Open Settings: has × button, no Done button.
    await emit(page, 'native-menu-action', 'app.settings');
    const settings = page.getByRole('dialog', { name: 'Settings' });
    await expect(settings).toBeVisible();
    await expect(settings.getByRole('button', { name: 'Done', exact: true })).toHaveCount(0);
    const closeBtn = settings.getByRole('button', { name: 'Close settings' });
    await expect(closeBtn).toBeVisible();

    // × closes Settings.
    await closeBtn.click();
    await expect(settings).toHaveCount(0);

    // Esc closes Settings.
    await emit(page, 'native-menu-action', 'app.settings');
    await expect(settings).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(settings).toHaveCount(0);

    // Scrim click closes Settings when no field holds content.
    await emit(page, 'native-menu-action', 'app.settings');
    await expect(settings).toBeVisible();
    await clickScrim(page);
    await expect(settings).toHaveCount(0);

    // Scrim click is blocked when a field inside Settings holds typed content (Benchmark search).
    await emit(page, 'native-menu-action', 'app.settings');
    await expect(settings).toBeVisible();
    await settings.getByRole('tab', { name: 'Benchmark' }).click();
    await settings.getByRole('button', { name: 'Load the board' }).click();
    const search = settings.getByPlaceholder('Search hardware');
    await expect(search).toBeVisible();
    await search.fill('M1 Pro');
    await clickScrim(page);
    await expect(settings).toBeVisible();

    // Esc still closes Settings even with typed content.
    await page.keyboard.press('Escape');
    await expect(settings).toHaveCount(0);
  });

  type MatrixRow = {
    name: string;
    scrimCloses: boolean;
    escCloses: boolean;
    open: (page: Page) => Promise<ReturnType<typeof dialogOf>>;
    reopen?: (page: Page) => Promise<ReturnType<typeof dialogOf>>;
    closeButton?: string;
    typeBeforeScrim?: (dialog: ReturnType<typeof dialogOf>) => Promise<void>;
  };

  const matrix: MatrixRow[] = [
    {
      name: 'About',
      scrimCloses: true,
      escCloses: true,
      closeButton: 'Close',
      open: async (page) => {
        await openApp(page, { ...withOutputs, worker: 'ready' });
        await emit(page, 'native-menu-action', 'open_about');
        return page.getByRole('dialog', { name: 'About LocalSR' });
      },
      reopen: async (page) => {
        await emit(page, 'native-menu-action', 'open_about');
        return page.getByRole('dialog', { name: 'About LocalSR' });
      },
    },
    {
      name: 'Engine manager',
      scrimCloses: true,
      escCloses: true,
      closeButton: 'Close',
      open: async (page) => {
        await openApp(page, { ...withOutputs, platform: 'Win32' });
        await emit(page, 'native-menu-action', 'app.settings');
        const settings = page.getByRole('dialog', { name: 'Settings' });
        await settings.getByRole('tab', { name: 'Performance' }).click();
        await settings.getByRole('button', { name: 'Change…' }).click();
        return page.getByRole('dialog', { name: 'Engine' });
      },
      reopen: async (page) => {
        const settings = page.getByRole('dialog', { name: 'Settings' });
        await settings.getByRole('button', { name: 'Change…' }).click();
        return page.getByRole('dialog', { name: 'Engine' });
      },
    },
    {
      name: 'FFmpeg notice',
      scrimCloses: true,
      escCloses: true,
      closeButton: 'Not now',
      open: async (page) => {
        await openApp(page, { ...withOutputs, worker: 'ready' });
        await emit(page, 'worker-message', {
          type: 'media_probe_failed',
          data: {
            reason: 'external_ffmpeg_required',
            media_path: '/Users/demo/Pictures/clip.mov',
          },
        });
        return page.getByRole('dialog', { name: /FFmpeg/ });
      },
      reopen: async (page) => {
        await emit(page, 'worker-message', {
          type: 'media_probe_failed',
          data: {
            reason: 'external_ffmpeg_required',
            media_path: '/Users/demo/Pictures/clip.mov',
          },
        });
        return page.getByRole('dialog', { name: /FFmpeg/ });
      },
    },
    {
      name: 'Model library',
      scrimCloses: false,
      escCloses: true,
      closeButton: 'Close model library',
      open: async (page) => {
        await openApp(page, { ...withOutputs, worker: 'ready' });
        await emit(page, 'native-menu-action', 'view.models');
        return page.getByRole('dialog', { name: 'Model library' });
      },
    },
    {
      name: 'Recipes',
      scrimCloses: false,
      escCloses: true,
      closeButton: 'Close recipes library',
      open: async (page) => {
        await openApp(page, { worker: 'ready', photos: 0 });
        await page.getByRole('button', { name: 'Start from a workflow…' }).click();
        return page.getByRole('dialog', { name: 'Recipes' });
      },
    },
    {
      name: 'Custom edit model',
      scrimCloses: false,
      escCloses: true,
      closeButton: 'Cancel',
      open: async (page) => {
        await openApp(page, { ...withOutputs, worker: 'ready' });
        await emit(page, 'native-menu-action', 'view.models');
        const library = page.getByRole('dialog', { name: 'Model library' });
        await library.getByRole('button', { name: /^Edit/ }).click();
        await library.getByRole('button', { name: 'Use your own edit model…' }).click();
        return page.getByRole('dialog', { name: 'Use your own edit model' });
      },
    },
    {
      name: 'Report a problem',
      scrimCloses: false,
      escCloses: true,
      closeButton: 'Cancel',
      open: async (page) => {
        await openApp(page, { ...withOutputs, worker: 'ready' });
        await emit(page, 'native-menu-action', 'help.report-problem');
        return page.getByRole('dialog', { name: 'Report a problem' });
      },
      typeBeforeScrim: async (dialog) => {
        await dialog.getByLabel('What happened?').fill('Typed notes');
      },
    },
    {
      name: 'Clear confirmation',
      scrimCloses: false,
      escCloses: true,
      closeButton: 'Cancel',
      open: async (page) => {
        await openApp(page, withOutputs);
        await showPane(page, 'media');
        await openClear(page);
        return dialogOf(page);
      },
    },
    {
      name: 'Stop prompt',
      scrimCloses: false,
      escCloses: true,
      open: async (page) => {
        await openApp(page, {
          ...withOutputs,
          photos: 0,
          videos: 1,
          worker: 'ready',
          runningVideo: true,
          settings: { ...withOutputs.settings, task: 'video', stopped_job_result: 'ask' },
        });
        await page.getByRole('button', { name: 'Cancel' }).click();
        return page.getByRole('dialog', { name: /^Stop / });
      },
    },
    {
      name: 'Software update',
      scrimCloses: false,
      escCloses: true,
      closeButton: 'Close',
      open: async (page) => {
        await openApp(page, { update: '0.9.0' });
        await emit(page, 'native-menu-action', 'app.updates');
        return page.getByRole('dialog', { name: 'Software update' });
      },
    },
    {
      name: 'Crash notice',
      scrimCloses: false,
      escCloses: true,
      open: async (page) => {
        await installFakeHost(page, {
          settings: { crash_reports: true },
          crashReports: [{ id: 'c1', report: { message: 'boom', os: 'macOS' } }],
        });
        await page.goto('/');
        return page.getByRole('dialog', { name: 'LocalSR quit unexpectedly last time.' });
      },
    },
    {
      name: 'Folder question',
      scrimCloses: false,
      escCloses: true,
      closeButton: 'Cancel',
      open: async (page) => {
        await openApp(page, {
          ...withOutputs,
          worker: 'ready',
          folderQuestion: {
            folder: '/fixture/frames',
            count: 24,
            first: 'shot_0001.png',
            last: 'shot_0024.png',
          },
        });
        await showPane(page, 'media');
        await page.getByRole('button', { name: 'Add folder…' }).click();
        return page.getByRole('dialog', { name: '24 numbered pictures' });
      },
    },
    {
      name: 'Benchmark share confirmation',
      scrimCloses: false,
      escCloses: true,
      closeButton: "Don't share",
      open: async (page) => {
        await openApp(page, {
          ...withOutputs,
          worker: 'ready',
          benchmark: 'finished',
          leaderboard: { entries: leaderboardEntries },
        });
        await emit(page, 'native-menu-action', 'app.settings');
        const settings = page.getByRole('dialog', { name: 'Settings' });
        await settings.getByRole('tab', { name: 'Benchmark' }).click();
        await settings.getByRole('button', { name: 'Share this result…' }).click();
        return page.getByRole('dialog', {
          name: 'Share this result on the public leaderboard?',
        });
      },
    },
    {
      name: 'Setup screen',
      scrimCloses: false,
      escCloses: false,
      open: async (page) => {
        await installFakeHost(page, { privacyPending: true });
        await page.goto('/');
        return page.getByRole('dialog', { name: 'Welcome to LocalSR' });
      },
    },
  ];

  for (const row of matrix) {
    test(`${row.name}: scrim=${row.scrimCloses ? 'closes' : 'blocked'}, esc=${row.escCloses ? 'closes' : 'blocked'}`, async ({
      page,
    }) => {
      const dialog = await row.open(page);
      await expect(dialog).toBeVisible();
      if (row.typeBeforeScrim) await row.typeBeforeScrim(dialog);

      await clickScrim(page);
      if (row.scrimCloses) {
        await expect(dialog).toHaveCount(0);
        // Re-open to check Esc dismissal (and explicit close button when present).
        const reopened = await (row.reopen ?? row.open)(page);
        await expect(reopened).toBeVisible();
        await page.keyboard.press('Escape');
        await expect(reopened).toHaveCount(0);
        if (row.closeButton) {
          const again = await (row.reopen ?? row.open)(page);
          await expect(again).toBeVisible();
          await again.getByRole('button', { name: row.closeButton, exact: true }).click();
          await expect(again).toHaveCount(0);
        }
      } else {
        await expect(dialog).toBeVisible();
        await page.keyboard.press('Escape');
        if (row.escCloses) {
          await expect(dialog).toHaveCount(0);
        } else {
          await expect(dialog).toBeVisible();
        }
      }
    });
  }
});

test.describe('no OK-only raw error dialogs (G-4)', () => {
  test('refused host calls surface a plain status-bar alert and open the structured Details dialog on demand', async ({
    page,
  }) => {
    await openApp(page, {
      ...withOutputs,
      worker: 'ready',
      installed: [...(withOutputs.installed ?? []), 'realesrgan_x4plus_anime_6b'],
    });
    await refuse(page, 'start_jobs', 'Error: No GPU available right now.');
    await page.getByRole('button', { name: 'Process all images 2' }).click();

    // No OK-only error dialog opens automatically.
    await expect(dialogOf(page)).toHaveCount(0);

    // Level 2 status-bar alert strips the raw `Error:` prefix and offers `Details`.
    const bar = page.locator('.status-bar');
    const alert = bar.getByRole('alert');
    await expect(alert).toBeVisible();
    await expect(alert).toContainText('Could not start');
    await expect(alert).toContainText('No GPU available right now.');
    await expect(alert).not.toContainText('Error:');

    // Clicking Details opens the Level 3 structured details dialog (not an OK-only modal).
    const detailsBtn = bar.getByRole('button', { name: 'Details', exact: true });
    await expect(detailsBtn).toBeVisible();
    await detailsBtn.click();

    const dialog = dialogOf(page);
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole('heading', { name: 'Could not start' })).toBeVisible();
    await expect(dialog.locator('.modal-message')).toHaveText('No GPU available right now.');
    await expect(dialog.getByRole('button', { name: 'OK', exact: true })).toHaveCount(0);
    await expect(dialog.getByRole('button', { name: 'Copy details', exact: true })).toBeVisible();
    await expect(dialog.getByRole('button', { name: 'Close', exact: true })).toBeVisible();

    const technical = dialog.locator('details.modal-raw-details');
    await expect(technical).toBeVisible();
    await expect(technical).not.toHaveAttribute('open', '');
    await technical.locator('summary').click();
    await expect(technical.locator('pre')).toContainText('Error: No GPU available right now.');

    await page.keyboard.press('Escape');
    await expect(dialogOf(page)).toHaveCount(0);
  });
});
