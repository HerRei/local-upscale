// The states the window audit captures. 01-15 repeat the q2a visual baseline's states (same ids)
// so the designers can cross-reference; 16+ are new.
import type { Page } from '@playwright/test';
import type { Scenario } from '../../e2e/fake-host';
import { dropFiles, emit, failDownload, hostCalls, progressDownload } from '../../e2e/fake-host';
import {
  empty,
  firstRun,
  objects,
  ready,
  sequence,
  tape,
  upscale,
  video,
  webpTooBig,
  withOutputs,
} from '../../e2e/fixtures';
import { dismissNotice } from './lib';
import { startWithDownload } from '../../e2e/app';

export type PaneName = 'media' | 'preview' | 'enhance';

export interface StateSpec {
  id: string;
  scenario: Scenario;
  /** Interface settings merged into scenario.settings. */
  settings?: Record<string, unknown>;
  /** Pane to show in the compact (< 1280 px) layout, after setup. */
  pane?: PaneName;
  setup: (page: Page) => Promise<void>;
  keepNotice?: boolean;
}

export async function showPane(page: Page, pane: PaneName): Promise<void> {
  const label = { media: 'Media', preview: 'Viewer', enhance: 'Enhance' }[pane];
  const button = page
    .getByRole('navigation', { name: 'Workspace' })
    .getByRole('button', { name: new RegExp(`^${label}( \\d+)?$`) });
  if (await button.isVisible().catch(() => false)) await button.click();
}

const RECIPE = {
  task: 'upscale',
  model_id: 'span_photo_x4',
  output_scale: 4,
  tile_size: 512,
  halo: 32,
  precision: 'fp32',
  safe_memory: false,
};

const PATCH: Scenario = {
  ...ready,
  features: [...(ready.features ?? []), 'patch_preview'],
  installed: ['localsr_quick_x4_v1', 'denoise_realplksr_1x'],
  settings: {
    ...(ready.settings ?? {}),
    output_scale: 4,
    fix_stages: [{ fix: 'noise', model_id: 'denoise_realplksr_1x' }],
    fixes: ['noise'],
  },
};

const pickOutputs = async (page: Page, labels: string[]) => {
  await showPane(page, 'media');
  await page.getByRole('tab', { name: /^Outputs/ }).click();
  for (const label of labels)
    await page.getByRole('checkbox', { name: `${label}, Alpine lake 1.jpg` }).check();
};

export const STATES: StateSpec[] = [
  { id: '01-empty', scenario: empty, setup: async () => {}, keepNotice: true },
  {
    id: '02-queue',
    scenario: { ...withOutputs, worker: 'ready', photos: 4, video: true, videoSelected: false },
    pane: 'media',
    setup: async () => {},
  },
  {
    id: '03-preview-square',
    scenario: PATCH,
    pane: 'preview',
    setup: async (page) => {
      await showPane(page, 'enhance');
      await page.locator('.foot-preview-btn').click();
      await showPane(page, 'preview');
      await page.getByTestId('patch-frame').waitFor({ state: 'visible' });
      await page.waitForFunction(() => {
        const el = document.querySelector<HTMLButtonElement>('.patch-view-btn');
        return Boolean(el && !el.disabled);
      });
    },
  },
  {
    id: '04-compare-split',
    scenario: { ...withOutputs, worker: 'ready' },
    pane: 'preview',
    setup: async (page) => {
      await pickOutputs(page, ['Original', 'SPAN ×4']);
      await page.getByRole('button', { name: 'Compare these 2' }).click();
      await page.locator('.compare-line').waitFor({ state: 'visible' });
    },
  },
  {
    id: '05-viewer-zoomed',
    scenario: ready,
    pane: 'preview',
    setup: async (page) => {
      await showPane(page, 'preview');
      await page.locator('.canvas-well').hover();
      const zoomIn = page.getByRole('button', { name: 'Zoom in' }).first();
      for (let i = 0; i < 3; i++) await zoomIn.click();
      await page.locator('.canvas-well').hover({ position: { x: 40, y: 40 } });
    },
  },
  {
    id: '06-model-library',
    scenario: ready,
    setup: async (page) => {
      await emit(page, 'native-menu-action', 'view.models');
      await page.getByRole('dialog', { name: 'Model library' }).waitFor({ state: 'visible' });
    },
  },
  {
    id: '07-sheet-output',
    scenario: ready,
    pane: 'enhance',
    setup: async (page) => {
      await showPane(page, 'enhance');
      await page.locator('.foot-output').click();
      await page.locator('#format').waitFor({ state: 'visible' });
    },
  },
  {
    id: '08-sheet-plan',
    scenario: ready,
    pane: 'enhance',
    setup: async (page) => {
      await showPane(page, 'enhance');
      await page.locator('.foot-plan').click();
      await page.getByRole('group', { name: 'Advanced settings' }).waitFor({ state: 'visible' });
    },
  },
  {
    id: '09-popover-fix',
    scenario: ready,
    pane: 'enhance',
    setup: async (page) => {
      await showPane(page, 'enhance');
      const noise = page.getByRole('checkbox', { name: 'Noise', exact: true });
      await noise.check();
      const btn = noise.locator('../..').locator('button.fix-value');
      if ((await btn.getAttribute('aria-expanded')) !== 'true') await btn.click();
      await page.getByRole('group', { name: 'Noise options' }).waitFor({ state: 'visible' });
    },
  },
  {
    id: '10-popover-recipes',
    scenario: {
      ...ready,
      recipes: [{ ...RECIPE, id: 'a', name: 'Phone photos' }],
      installed: [...(ready.installed ?? []), 'span_photo_x4'],
      settings: { ...ready.settings, recipe_pins: ['a'] },
    },
    pane: 'enhance',
    setup: async (page) => {
      await showPane(page, 'enhance');
      await page.getByRole('button', { name: 'Recipes', exact: true }).click();
      await page.getByRole('button', { name: 'Browse recipes…' }).waitFor({ state: 'visible' });
    },
  },
  {
    id: '11-dialog-recipes',
    scenario: {
      ...ready,
      recipes: [
        { ...RECIPE, id: 'a', name: 'Phone photos' },
        { ...RECIPE, id: 'b', name: 'Old slides', output_scale: 2 },
      ],
      installed: [...(ready.installed ?? []), 'span_photo_x4'],
      settings: { ...ready.settings, recipe_pins: ['a'] },
    },
    setup: async (page) => {
      await showPane(page, 'enhance');
      await page.getByRole('button', { name: 'Recipes', exact: true }).click();
      await page.getByRole('button', { name: 'Browse recipes…' }).click();
      await page.getByRole('dialog', { name: 'Recipes' }).waitFor({ state: 'visible' });
    },
  },
  {
    id: '12-settings',
    scenario: { ...withOutputs, worker: 'ready' },
    setup: async (page) => {
      await emit(page, 'native-menu-action', 'app.settings');
      await page.getByRole('dialog', { name: 'Settings' }).waitFor({ state: 'visible' });
    },
  },
  {
    id: '13-running',
    scenario: {
      ...ready,
      photos: 4,
      running: true,
      rows: {
        1: { status: 'running', progress: 42, elapsed_seconds: 12 },
        2: { status: 'queued' },
      },
    },
    pane: 'media',
    setup: async () => {},
  },
  {
    id: '14-finished',
    scenario: { ...withOutputs, worker: 'ready', finished: true, pairs: true },
    pane: 'preview',
    setup: async () => {},
  },
  {
    id: '15-errors',
    scenario: {
      ...ready,
      photos: 2,
      unreadable: {
        name: 'damaged_photo.cr3',
        error: 'Cannot open damaged_photo.cr3: the file ends unexpectedly.',
      },
    },
    pane: 'preview',
    setup: async () => {},
  },
  {
    id: '16-long-names',
    scenario: { ...ready, photos: 1 },
    pane: 'media',
    setup: async (page) => {
      await dropFiles(page, [
        '/Users/test/Pictures/2026-08-14 Wedding of Anna-Lena & Maximilian — church, ceremony, second shooter (edited, final v3).jpg',
        '/Users/test/Pictures/Grandma_Kodachrome_slide_scan_1974_Engadin_Silsersee_PROPHOTO_16bit_4800dpi.tif',
        '/Users/test/Pictures/IMG_20261103_174512_HDR_PORTRAIT_MODE_TELEPHOTO_3X.HEIC',
      ]);
      await page
        .getByText(/Wedding of Anna-Lena/)
        .first()
        .waitFor({ state: 'visible' });
      await page
        .getByText(/Wedding of Anna-Lena/)
        .first()
        .click();
    },
  },
  {
    id: '17-odd-formats',
    scenario: { ...ready, photos: 0 },
    pane: 'enhance',
    setup: async (page) => {
      await dropFiles(page, [
        '/Users/test/Pictures/IMG_2041.HEIC',
        '/Users/test/Pictures/Slide scan 16-bit.tif',
        '/Users/test/Pictures/DSC08812.ARW',
        '/Users/test/Pictures/M31 stack.fits',
      ]);
      await page.getByText('Slide scan 16-bit.tif').first().waitFor({ state: 'visible' });
      await page.getByText('Slide scan 16-bit.tif').first().click();
    },
  },
  { id: '18-sequence', scenario: sequence, pane: 'enhance', setup: async () => {} },
  { id: '19-tape-video', scenario: tape, pane: 'enhance', setup: async () => {} },
  {
    id: '20-video',
    scenario: { ...video, worker: 'ready' },
    pane: 'enhance',
    setup: async () => {},
  },
  { id: '21-huge-webp', scenario: webpTooBig, pane: 'enhance', setup: async () => {} },
  {
    id: '22-job-failed',
    scenario: {
      ...ready,
      photos: 3,
      settings: {
        ...ready.settings,
        task: 'upscale' as const,
        output_scale: 4,
        safe_memory: false,
      },
      failedJobs: [
        {
          media: 1,
          id: 'job-photo-1',
          kind: 'upscale' as const,
          scale: 4,
          error:
            'The engine ran out of memory while upscaling tile 14 of 48. Try a smaller tile size or Safe memory mode.',
        },
      ],
    },
    pane: 'media',
    setup: async (page) => {
      const alert = page.getByRole('alert', { name: 'Last error' });
      await alert.waitFor({ state: 'visible' });
      await alert.scrollIntoViewIfNeeded();
      await page
        .getByRole('button', { name: 'Try again with Safe memory' })
        .waitFor({ state: 'visible' });
    },
  },
  {
    id: '23-download-failed',
    scenario: { ...ready, installed: [], concurrentDownloads: true },
    pane: 'enhance',
    setup: async (page) => {
      await showPane(page, 'enhance');
      await page.getByRole('checkbox', { name: 'Noise', exact: true }).check();
      await (await startWithDownload(page)).click();
      await page.waitForFunction(async () => {
        const calls = (
          window as unknown as {
            __fakeHost?: { calls: Array<{ command: string; args: { modelId?: string } }> };
          }
        ).__fakeHost?.calls;
        return Boolean(calls?.some((c) => c.command === 'download_model'));
      });
      const downloads = await hostCalls(page, 'download_model');
      const activeIds = [
        ...new Set(
          downloads
            .map((call) => String((call.args as { modelId?: string } | undefined)?.modelId ?? ''))
            .filter(Boolean),
        ),
      ];
      for (const activeId of activeIds) {
        await progressDownload(page, activeId, 24);
        await failDownload(page, activeId, 'network timeout', { reason: 'offline' });
      }
      await page.getByText('Download interrupted').first().waitFor({ state: 'visible' });
    },
  },
  {
    id: '24-engine-unavailable',
    scenario: { ...upscale, worker: 'unavailable', engineGivenUp: true },
    setup: async () => {},
  },
  {
    id: '25-first-run',
    scenario: { ...firstRun, privacyPending: true },
    keepNotice: true,
    setup: async (page) => {
      await page.waitForTimeout(300);
    },
  },
  {
    id: '26-compare-boxes',
    scenario: { ...withOutputs, worker: 'ready' },
    pane: 'preview',
    setup: async (page) => {
      await pickOutputs(page, ['Original', 'SPAN ×4', 'HAT-S ×4', 'RealESRGAN ×4']);
      await page.getByRole('button', { name: 'Compare these 4' }).click();
      await page.getByRole('list', { name: 'Compared items' }).waitFor({ state: 'visible' });
    },
  },
  {
    id: '27-edit-task',
    scenario: {
      ...upscale,
      task: 'edit',
      worker: 'ready',
      features: ['image_edit'],
      editRuntime: '/fixture/sd-cli',
      settings: { edit_model_id: 'flux2_klein_4b_q4_0' },
      installed: [],
    },
    pane: 'enhance',
    setup: async () => {},
  },
  {
    id: '28-scale-125',
    scenario: { ...withOutputs, worker: 'ready', photos: 3 },
    settings: { interface_scale: 125 },
    setup: async () => {},
  },
  {
    id: '29-objects-paint',
    scenario: objects,
    pane: 'preview',
    setup: async (page) => {
      await showPane(page, 'enhance');
      const remove = page.getByRole('checkbox', { name: 'Remove objects', exact: true });
      if (await remove.isVisible().catch(() => false)) await remove.check();
      await page.waitForTimeout(300);
    },
  },
];

export async function prepare(page: Page, spec: StateSpec): Promise<void> {
  if (!spec.keepNotice) await dismissNotice(page);
  await spec.setup(page);
}
