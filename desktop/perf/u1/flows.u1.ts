// The eight user tasks of the U1 brief, step by step at 1280x800 (dark). Each step records the
// action, a screenshot, the status line, the enabled buttons in the foot and any dialog.
import { test, type Page } from '@playwright/test';
import {
  answer,
  emit,
  failDownload,
  finishDownload,
  hostCalls,
  progressDownload,
} from '../../e2e/fake-host';
import { ready, video, withOutputs } from '../../e2e/fixtures';
import { dismissNotice, open, saveJson, shot, themed } from './lib';
import { startWithDownload } from '../../e2e/app';

type Step = Record<string, unknown>;

async function look(page: Page) {
  return page.evaluate(() => {
    const text = (sel: string) =>
      [...document.querySelectorAll(sel)]
        .map((el) => (el as HTMLElement).innerText.trim().replace(/\s+/g, ' '))
        .filter(Boolean);
    const foot = [...document.querySelectorAll('.status-actions button, .button.start')]
      .filter((b) => (b as HTMLElement).offsetParent)
      .map(
        (b) =>
          `${(b as HTMLElement).innerText.trim()}${(b as HTMLButtonElement).disabled ? ' [disabled]' : ''}`,
      );
    return {
      status: text('.status-copy').join(' | ').slice(0, 300),
      foot,
      dialogs: [...document.querySelectorAll('[role="dialog"]')].map(
        (d) =>
          d.getAttribute('aria-label') ||
          (d.querySelector('h2') as HTMLElement | null)?.innerText ||
          'dialog',
      ),
      alerts: text('[role="alert"]').map((t) => t.slice(0, 160)),
    };
  });
}

function recorder(page: Page, task: string) {
  page.setDefaultTimeout(6000);
  const steps: Step[] = [];
  let n = 0;
  return {
    steps,
    async step(action: string, run: () => Promise<void>, clicks = 1) {
      n++;
      const entry: Step = { n, action, clicks };
      const t0 = Date.now();
      try {
        await run();
      } catch (error) {
        entry.miss = String(error).split('\n')[0].slice(0, 300);
      }
      entry.ms = Date.now() - t0;
      await page.waitForTimeout(250);
      entry.shot = await shot(page, `flow-${task}-${String(n).padStart(2, '0')}`);
      Object.assign(entry, await look(page));
      steps.push(entry);
    },
  };
}

test('T1 upscale one photo, from an empty window', async ({ page }) => {
  await open(page, themed({ ...ready, photos: 0, startRuns: true }, 'dark'));
  const r = recorder(page, 'T1');
  await r.step('empty window (notice still up)', async () => {}, 0);
  await r.step('Not now on the engine notice', () => dismissNotice(page));
  await r.step('Add files… (file dialog answers one photo)', async () => {
    await answer(page, 'choose_media_files', ['/Users/test/Pictures/Harbour at dusk.jpg']);
    await page.getByRole('button', { name: 'Add files…' }).first().click();
    await page.getByText('Harbour at dusk.jpg').first().waitFor();
  });
  await r.step('Upscale selected', async () => {
    await page.locator('.start.scope-all, .start.scope-one').first().click();
    await page.waitForTimeout(500);
  });
  const starts = await hostCalls(page, 'start_jobs');
  await r.step(
    'engine reports 60 %',
    async () => {
      await emit(page, 'worker-message', {
        type: 'progress',
        data: {
          job_id: 'job-photo-1',
          percentage: 60,
          completed_tiles: 6,
          total_tiles: 10,
          elapsed_seconds: 6,
          estimated_remaining_seconds: 4,
        },
      });
    },
    0,
  );
  await r.step(
    'job_completed',
    async () => {
      await emit(page, 'worker-message', {
        type: 'job_completed',
        data: {
          job_id: 'job-photo-1',
          output_path: '/Users/test/Pictures/LocalSR Results/Harbour at dusk_upscaled_4x.png',
        },
      });
      await page.waitForTimeout(500);
    },
    0,
  );
  saveJson('flow-T1', { steps: r.steps, startJobsArgs: starts.map((c) => c.args) });
});

test('T2 a batch from a folder', async ({ page }) => {
  await open(page, themed({ ...ready, photos: 0, startRuns: true }, 'dark'));
  await dismissNotice(page);
  const r = recorder(page, 'T2');
  const paths = Array.from(
    { length: 6 },
    (_, i) => `/Users/test/Pictures/Trip/IMG_10${i + 10}.jpg`,
  );
  await r.step('Add folder… (folder dialog answers Trip, 6 photos)', async () => {
    await answer(page, 'choose_media_folder', '/Users/test/Pictures/Trip');
    await answer(page, 'scan_media_folder', paths);
    await page.getByRole('button', { name: 'Add folder…' }).first().click();
    await page.getByText('IMG_1015.jpg').first().waitFor();
  });
  await r.step('look at the foot: Process this image / Process all images', async () => {}, 0);
  await r.step('Process all images', async () => {
    await page.getByRole('button', { name: /^Process all/ }).click();
    await page.waitForTimeout(500);
  });
  const starts = await hostCalls(page, 'start_jobs');
  const saves = await hostCalls(page, 'save_settings');
  saveJson('flow-T2', {
    steps: r.steps,
    startJobsArgs: starts.map((c) => c.args),
    saveSettings: saves.map(
      (c) => (c.args as { settings?: { output_directory?: string } }).settings?.output_directory,
    ),
  });
});

test('T3 compare before and after', async ({ page }) => {
  await open(page, themed({ ...withOutputs, worker: 'ready' }, 'dark'));
  await dismissNotice(page);
  const r = recorder(page, 'T3');
  await r.step('photo with results selected (Preview tab)', async () => {}, 0);
  await r.step('Split in the Comparison view switch', async () => {
    await page
      .getByRole('radiogroup', { name: 'Comparison view' })
      .getByRole('radio', { name: 'Split' })
      .click();
  });
  await r.step('Outputs tab', async () => {
    await page.getByRole('tab', { name: /^Outputs/ }).click();
  });
  await r.step(
    'tick Original and HAT-S ×4',
    async () => {
      await page.getByRole('checkbox', { name: 'Original, Alpine lake 1.jpg' }).check();
      await page.getByRole('checkbox', { name: 'HAT-S ×4, Alpine lake 1.jpg' }).check();
    },
    2,
  );
  await r.step('Compare these 2', async () => {
    await page.getByRole('button', { name: 'Compare these 2' }).click();
    await page.locator('.compare-line').waitFor();
  });
  await r.step('Boxes', async () => {
    await page
      .getByRole('radiogroup', { name: 'Compare layout' })
      .getByRole('radio', { name: 'Boxes' })
      .click();
  });
  saveJson('flow-T3', { steps: r.steps });
});

test('T4 pick a model and download it', async ({ page }) => {
  await open(page, themed({ ...ready, concurrentDownloads: true }, 'dark'));
  await dismissNotice(page);
  const r = recorder(page, 'T4');
  await r.step('Choose others… on the Model row', async () => {
    await page.getByRole('button', { name: 'Choose others…' }).click();
  });
  await r.step('All N models… at the foot of the list', async () => {
    await page
      .getByRole('button', { name: /^All \d+ models/ })
      .first()
      .click();
    await page.getByRole('dialog', { name: 'Model library' }).waitFor();
  });
  const library = page.getByRole('dialog', { name: 'Model library' });
  await r.step('select HAT-S ×4', async () => {
    await library
      .getByRole('button', { name: /^HAT-S ×4/ })
      .first()
      .click();
  });
  await r.step('Download', async () => {
    await library
      .getByRole('button', { name: /^Download / })
      .first()
      .click();
    await progressDownload(page, 'hat_s_x4', 40);
  });
  await r.step(
    'download finishes',
    async () => {
      await finishDownload(page, 'hat_s_x4');
      await page.waitForTimeout(400);
    },
    0,
  );
  await r.step('Use for this job (if offered)', async () => {
    await library
      .getByRole('button', { name: /Use for this job|^Use$|Choose/ })
      .first()
      .click({ timeout: 3000 });
  });
  await r.step(
    'back in the panel',
    async () => {
      if (await library.isVisible().catch(() => false)) await page.keyboard.press('Escape');
    },
    0,
  );
  saveJson('flow-T4', { steps: r.steps });
});

test('T5 a fix step that needs a download', async ({ page }) => {
  await open(page, themed({ ...ready }, 'dark'));
  await dismissNotice(page);
  const r = recorder(page, 'T5');
  await r.step('tick Noise', async () => {
    await page.getByRole('checkbox', { name: 'Noise', exact: true }).check();
  });
  await r.step('open the Noise value', async () => {
    const btn = page
      .getByRole('checkbox', { name: 'Noise', exact: true })
      .locator('../..')
      .locator('button.fix-value');
    await btn.click();
  });
  await r.step('Preview (square) from the foot', async () => {
    await page.keyboard.press('Escape');
    await page.locator('.foot-preview-btn').click({ timeout: 3000 });
  });
  await r.step('Advanced settings (plan sheet)', async () => {
    await page.keyboard.press('Escape');
    await page.locator('.foot-plan').click();
  });
  saveJson('flow-T5', { steps: r.steps });
});

test('T6 video', async ({ page }) => {
  await open(page, themed({ ...video, worker: 'ready', photos: 1, videoSelected: true }, 'dark'));
  await dismissNotice(page);
  const r = recorder(page, 'T6');
  await r.step('video selected', async () => {}, 0);
  await r.step(
    'scroll the Enhance panel to its end',
    async () => {
      await page
        .locator('.inspector-scroll, .enhance-scroll, .inspector')
        .first()
        .evaluate((el) => el.scrollTo(0, 99999));
    },
    0,
  );
  await r.step('Output row (video output sheet)', async () => {
    await page.locator('.foot-output').click();
  });
  await r.step('Preview menu in the foot', async () => {
    await page.keyboard.press('Escape');
    await page.locator('.foot-preview-btn').click({ timeout: 3000 });
  });
  saveJson('flow-T6', { steps: r.steps });
});

test('T7 export settings', async ({ page }) => {
  await open(page, themed({ ...ready }, 'dark'));
  await dismissNotice(page);
  const r = recorder(page, 'T7');
  await r.step('Output row', async () => {
    await page.locator('.foot-output').click();
  });
  await r.step('Format: TIFF', async () => {
    const options = await page.locator('#format option').allInnerTexts();
    const tiff = options.find((o) => /TIFF/.test(o)) ?? options[1];
    await page.locator('#format').selectOption({ label: tiff });
  });
  await r.step('Save to: Choose…', async () => {
    await answer(page, 'choose_output_directory', '/Users/test/Desktop/Upscaled');
    await page
      .getByRole('button', { name: /Choose…|Save to/ })
      .first()
      .click();
  });
  await r.step('Name: Change…', async () => {
    await page
      .getByRole('button', { name: /Change…|^Name/ })
      .first()
      .click();
  });
  const formats = await page
    .locator('#format option')
    .allInnerTexts()
    .catch(() => []);
  saveJson('flow-T7', { steps: r.steps, formats });
});

test('T8 recover from errors', async ({ page }) => {
  await open(page, themed({ ...ready, photos: 3, running: true }, 'dark'));
  const r = recorder(page, 'T8');
  await r.step(
    'a job fails',
    async () => {
      await dismissNotice(page);
      await emit(page, 'worker-message', {
        type: 'job_failed',
        data: {
          job_id: 'job-photo-1',
          error_message: 'The engine ran out of memory while upscaling tile 14 of 48.',
        },
      });
    },
    0,
  );
  await r.step('select the failed row', async () => {
    await page.getByText('Alpine lake 1.jpg').first().click();
  });
  saveJson('flow-T8a', { steps: r.steps });

  await open(page, themed({ ...ready, installed: [], concurrentDownloads: true }, 'dark'));
  await dismissNotice(page);
  const d = recorder(page, 'T8b');
  await d.step('Download …, then upscale', async () => {
    await (await startWithDownload(page)).click();
    await progressDownload(page, 'localsr_quick_x4_v1', 30);
  });
  await d.step(
    'the download fails (offline)',
    async () => {
      await failDownload(page, 'localsr_quick_x4_v1', 'network timeout', { reason: 'offline' });
    },
    0,
  );
  saveJson('flow-T8b', { steps: d.steps });
});
