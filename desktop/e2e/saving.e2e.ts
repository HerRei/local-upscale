import { expect, test, type Page } from '@playwright/test';
import { openApp } from './app';
import { failSave, finishSave, hostEvents, playSave } from './fake-host';
import { ready } from './fixtures';

// What the window hears while the running photo's result is written, in order: the write
// begins, the picture is in memory, the picture itself, then the end that says whether the file
// is in place. The window's look of it is not tested here.

const JOB = 'job-photo-1';

/** The worker messages the window heard about the running photo, from its last tile on. */
async function saveMessages(page: Page) {
  const events = await hostEvents(page);
  const job = events.filter(
    (event) => event.event === 'worker-message' && event.data?.job_id === JOB,
  );
  return job.slice(job.map((event) => event.type).lastIndexOf('progress'));
}

async function runtime(page: Page) {
  return page.evaluate(async () => {
    const internals = (
      window as unknown as {
        __TAURI_INTERNALS__: { invoke: (command: string) => Promise<unknown> };
      }
    ).__TAURI_INTERNALS__;
    const snapshot = (await internals.invoke('get_snapshot')) as {
      runtime: { saving?: Array<Record<string, unknown>>; result_preview_data_url: string };
    };
    return snapshot.runtime;
  });
}

test.describe('the save of a photo', () => {
  test('reaches the window in the contract order, by job id, until the file is in place', async ({
    page,
  }) => {
    const errors: string[] = [];
    page.on('pageerror', (error) => errors.push(String(error)));
    await openApp(page, { ...ready, running: true, saving: { hold: true } });
    await playSave(page);

    const held = await saveMessages(page);
    expect(held.map((event) => event.type)).toEqual([
      'progress',
      'engine_status',
      'result_picture_ready',
      'preview_ready',
    ]);
    // Every message reached the window's listener.
    expect(held.every((event) => event.listeners > 0)).toBe(true);
    const [, writing, picture, preview] = held;
    expect(writing.data).toMatchObject({
      message: 'Writing a 6,400 × 4,268 PNG (27 MP).',
      saving: true,
    });
    expect(picture.data).toEqual({ job_id: JOB, width: 6400, height: 4268 });
    expect(preview.data).toMatchObject({
      image_path: '',
      width: 6400,
      height: 4268,
      preview_width: 2048,
      preview_height: 1366,
    });
    expect(preview.data).not.toHaveProperty('jpeg_base64');
    const previewUrl = String(preview.data?.preview_url ?? '');
    expect(previewUrl).not.toBe('');

    // Until the end, the host lists the save by its job; nothing says the file exists yet.
    let state = await runtime(page);
    expect(state.saving).toEqual([
      {
        job_id: JOB,
        width: 6400,
        height: 4268,
        preview_url: previewUrl,
        preview_width: 2048,
        preview_height: 1366,
      },
    ]);
    expect(held.some((event) => event.type === 'job_completed')).toBe(false);

    await finishSave(page);
    const ended = await saveMessages(page);
    expect(ended.map((event) => event.type)).toEqual([
      'progress',
      'engine_status',
      'result_picture_ready',
      'preview_ready',
      'job_completed',
    ]);
    expect(ended[4].data?.output_path).toBe(`/fixture/results/${JOB}.png`);
    state = await runtime(page);
    expect(state.saving).toEqual([]);
    // The finished picture stays on screen until the saved file's own preview replaces it.
    expect(state.result_preview_data_url).toBe(previewUrl);
    expect(errors).toEqual([]);
  });

  test('ends with job_failed and no result when the write fails', async ({ page }) => {
    await openApp(page, { ...ready, running: true, saving: { hold: true } });
    await playSave(page);
    const message =
      'A file named "Alpine lake 1.png" already exists in the output folder. ' +
      'Nothing was replaced, and this result was not saved.';
    await failSave(page, message);
    const ended = await saveMessages(page);
    expect(ended.map((event) => event.type)).toEqual([
      'progress',
      'engine_status',
      'result_picture_ready',
      'preview_ready',
      'job_failed',
    ]);
    expect(ended[4].data?.error_message).toBe(message);
    const state = await runtime(page);
    expect(state.saving).toEqual([]);
    expect(state.result_preview_data_url).toBe('');
  });
});
