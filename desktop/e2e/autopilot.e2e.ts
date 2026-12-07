import { expect, test, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import {
  emit,
  failDownload,
  finishDownload,
  hostCalls,
  progressDownload,
  type Scenario,
} from './fake-host';
import { ready } from './fixtures';

// Suggestions (Settings › Labs & Suggest button): the check on a click, Custom recipe card,
// Apply recipe and Undo. The host is the fake one; its plan follows the scenario.
// Screenshots for review are written only when LOCALSR_E2E_SHOTS_DIR names a folder.
const SHOTS = process.env.LOCALSR_E2E_SHOTS_DIR;
const NAFNET = 'nafnet_sidd_width64';

const scenario = (suggestions: NonNullable<Scenario['suggestions']> = {}): Scenario => ({
  ...ready,
  features: [...(ready.features ?? []), 'diagnosis', 'fix_strength', 'stage_params_and_masks'],
  installed: [...(ready.installed ?? []), NAFNET, 'fbcnn_color'],
  settings: { ...ready.settings, quality: 'best', suggestions: true },
  suggestions,
});

async function open(page: Page, scene: Scenario): Promise<void> {
  await openApp(page, scene);
  await showPane(page, 'enhance');
  await page.getByRole('button', { name: 'Not now' }).click();
}

const card = (page: Page) => page.getByRole('group', { name: 'Custom recipe' });
const suggestButton = (page: Page) => page.getByRole('button', { name: 'Suggest', exact: true });
const fix = (page: Page, name: string) =>
  page.getByRole('group', { name: 'Clean up' }).getByRole('checkbox', { name, exact: true });
const shot = async (page: Page, name: string, testInfo: { project: { name: string } }) => {
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}-${testInfo.project.name}.png` });
};

test('Suggestions off: no Custom recipe card is drawn before clicking Suggest', async ({
  page,
}) => {
  await open(page, { ...scenario(), settings: { ...ready.settings, suggestions: false } });
  await expect(card(page)).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Check this photo' })).toHaveCount(0);
});

test('the Labs switch turns Suggestions on, and Suggest is offered in the panel', async ({
  page,
}, testInfo) => {
  await open(page, { ...scenario(), settings: { ...ready.settings, suggestions: false } });
  await emit(page, 'native-menu-action', 'app.settings');
  const settings = page.getByRole('dialog', { name: 'Settings' });
  await settings.getByRole('tab', { name: 'Labs' }).click();
  await shot(page, '0-labs-off', testInfo);
  await settings.getByRole('switch', { name: 'Suggestions' }).check();
  await shot(page, '0-labs-on', testInfo);
  expect((await hostCalls(page, 'set_preference')).map((call) => call.args)).toContainEqual({
    name: 'suggestions',
    value: true,
  });
  await page.keyboard.press('Escape');
  await expect(suggestButton(page)).toBeVisible();
  await expect(suggestButton(page)).toBeEnabled();
});

test('without the check in the engine there is no Labs tab', async ({ page }) => {
  await openApp(page, { ...ready, settings: { ...ready.settings, suggestions: false } });
  await emit(page, 'native-menu-action', 'app.settings');
  await expect(
    page.getByRole('dialog', { name: 'Settings' }).getByRole('tab', { name: 'Labs' }),
  ).toHaveCount(0);
});

test('Suggest checks the photo and shows Found and Custom recipe; nothing is ticked until Apply recipe', async ({
  page,
}, testInfo) => {
  await open(page, scenario({ download: 464_000_000 }));
  await expect(card(page)).toHaveCount(0);
  await shot(page, '1-not-checked', testInfo);
  await suggestButton(page).click();
  await expect(card(page).getByText('Found: Strong noise')).toBeVisible();
  await expect(card(page).locator('.recipe-step-name')).toHaveText('+ Noise');
  await expect(card(page).locator('.recipe-step-detail')).toHaveText(/· Full$/);
  await expect(card(page).getByText(/464 MB download/)).toBeVisible();
  await expect(fix(page, 'Noise')).not.toBeChecked();
  await shot(page, '2-found-suggested', testInfo);
  expect(await hostCalls(page, 'request_diagnosis')).toHaveLength(1);
  expect(await hostCalls(page, 'use_suggestion')).toHaveLength(0);
});

test('Apply recipe ticks the fix with its model; Undo puts it back', async ({ page }, testInfo) => {
  await open(page, scenario());
  await suggestButton(page).click();
  await card(page).getByRole('button', { name: 'Apply recipe' }).click();
  await expect(card(page).getByText('Custom recipe active')).toBeVisible();
  await expect(fix(page, 'Noise')).toBeChecked();
  await expect(card(page).getByRole('button', { name: 'Apply recipe' })).toHaveCount(0);
  await shot(page, '3-in-use', testInfo);
  // The suggestion's model stays when another fix is ticked (4.3): a tick chooses models again.
  const noiseRow = fix(page, 'Noise').locator('../..');
  const model = await noiseRow.locator('.fix-value-name, .fix-value').first().textContent();
  await fix(page, 'JPEG artifacts').check();
  await expect(noiseRow.locator('.fix-value-name, .fix-value').first()).toHaveText(model ?? '');
  await card(page).getByRole('button', { name: 'Undo' }).click();
  await expect(card(page).getByText('Custom recipe active')).toHaveCount(0);
  await expect(fix(page, 'Noise')).not.toBeChecked();
  await expect(fix(page, 'JPEG artifacts')).toBeChecked();
});

test('Quick with no plan worth its time says so, and what Best would do', async ({
  page,
}, testInfo) => {
  await open(page, {
    ...scenario({ quickNothing: true }),
    settings: { ...ready.settings, quality: 'quick', suggestions: true },
  });
  await suggestButton(page).click();
  await expect(card(page).getByText('No extra fix at Quick, Best would tick Noise')).toBeVisible();
  await expect(card(page).getByRole('button', { name: 'Apply recipe' })).toHaveCount(0);
  await shot(page, '4-nothing-at-quick', testInfo);
});

test('a clean photo reads Looks clean, with no Apply recipe', async ({ page }) => {
  await open(page, scenario({ finding: 'none' }));
  await suggestButton(page).click();
  await expect(card(page).getByText('Looks clean')).toBeVisible();
  await expect(card(page).getByText(/No noise, blur or compression issues detected/)).toBeVisible();
  await expect(card(page).getByRole('button', { name: 'Apply recipe' })).toHaveCount(0);
});

test('a failed check offers Try again', async ({ page }, testInfo) => {
  await open(page, scenario({ fail: true }));
  await suggestButton(page).click();
  await expect(card(page).getByText('Could not check this photo.')).toBeVisible();
  await shot(page, '5-failed', testInfo);
  await expect(card(page).getByRole('button', { name: 'Try again' })).toBeVisible();
});

test('a check the host refuses shows its sentence', async ({ page }) => {
  await open(
    page,
    scenario({ reject: 'A job is running on the CPU. Check this photo when it has finished.' }),
  );
  await suggestButton(page).click();
  await expect(
    card(page).getByRole('status').filter({ hasText: 'A job is running on the CPU' }),
  ).toBeVisible();
});

test('settings the check does not cover explain why and offer switching back', async ({
  page,
}, testInfo) => {
  await open(page, scenario());
  await page.getByLabel('Content', { exact: true }).selectOption('illustration');
  await suggestButton(page).click();
  await expect(
    card(page).getByText('Content is set to Illustration. Suggestions are tuned for photos.'),
  ).toBeVisible();
  await expect(card(page).getByRole('button', { name: 'Check this photo' })).toHaveCount(0);
  await expect(card(page).getByRole('button', { name: 'Switch to Photo & suggest' })).toBeVisible();
  await shot(page, '6-not-offered', testInfo);
  await card(page).getByRole('button', { name: 'Switch to Photo & suggest' }).click();
  await expect(page.getByLabel('Content', { exact: true })).toHaveValue('photo');
  await expect(card(page).getByText('Found: Strong noise')).toBeVisible();
});

const DIAGNOSIS = 'localsr_diagnosis_v1';
const missing = (extra: Partial<NonNullable<Scenario['suggestions']>> = {}): Scenario => ({
  ...scenario({ modelMissing: 9_000_000, ...extra }),
  concurrentDownloads: true,
});

test('the helper model missing downloads it instead of running a check', async ({
  page,
}, testInfo) => {
  await open(page, missing());
  await suggestButton(page).click();
  await expect(card(page).getByText('Downloading the check… 0 %')).toBeVisible();
  expect(await hostCalls(page, 'download_model')).toHaveLength(1);
  expect(await hostCalls(page, 'request_diagnosis')).toHaveLength(0);
  await shot(page, '7-model-missing', testInfo);
});

test('the download shows its progress, then the photo is checked without a second click', async ({
  page,
}, testInfo) => {
  await open(page, missing());
  await suggestButton(page).click();
  await expect(card(page).getByText('Downloading the check… 0 %')).toBeVisible();
  await progressDownload(page, DIAGNOSIS, 42);
  await expect(card(page).getByText('Downloading the check… 42 %')).toBeVisible();
  await expect(card(page).getByRole('button', { name: 'Cancel' })).toBeVisible();
  await shot(page, '8-downloading', testInfo);
  await progressDownload(page, DIAGNOSIS, 100, { phase: 'verifying' });
  await expect(card(page).getByText('Verifying…')).toBeVisible();
  await expect(card(page).getByRole('button', { name: 'Cancel' })).toHaveCount(0);
  await shot(page, '9-verifying', testInfo);
  await finishDownload(page, DIAGNOSIS);
  await expect(card(page).getByText('Found: Strong noise')).toBeVisible();
  expect(await hostCalls(page, 'request_diagnosis')).toHaveLength(1);
  expect(await hostCalls(page, 'use_suggestion')).toHaveLength(0);
});

test('Cancel stops the download and offers it again', async ({ page }) => {
  await open(page, missing());
  await suggestButton(page).click();
  await progressDownload(page, DIAGNOSIS, 10);
  await card(page).getByRole('button', { name: 'Cancel' }).click();
  await expect(
    card(page).getByRole('button', { name: 'Check this photo · 9 MB download' }),
  ).toBeVisible();
  expect(await hostCalls(page, 'request_diagnosis')).toHaveLength(0);
});

test('a failed download says so with Try again, and a second try starts it again', async ({
  page,
}, testInfo) => {
  await open(page, missing());
  await suggestButton(page).click();
  await progressDownload(page, DIAGNOSIS, 10);
  await failDownload(page, DIAGNOSIS, 'HTTP 503', { reason: 'server' });
  await expect(card(page).getByText('Could not download the check.')).toBeVisible();
  await shot(page, '10-download-failed', testInfo);
  await card(page).getByRole('button', { name: 'Try again' }).click();
  await expect(card(page).getByText(/^Downloading the check… \d+ %$/)).toBeVisible();
  await finishDownload(page, DIAGNOSIS);
  await expect(card(page).getByText('Found: Strong noise')).toBeVisible();
});

test('a refused Apply recipe reads Not applied, with no instruction', async ({
  page,
}, testInfo) => {
  await open(page, scenario({ refuseUse: true }));
  await suggestButton(page).click();
  await card(page).getByRole('button', { name: 'Apply recipe' }).click();
  const line = card(page).getByText('Not applied: the photo or the settings changed.');
  await expect(line).toBeVisible();
  await expect(card(page).getByText(/Check again/)).toHaveCount(0);
  await expect(card(page).getByRole('button', { name: 'Apply recipe' })).toBeVisible();
  await shot(page, '11-not-used', testInfo);
});

test('Edit draws no Custom recipe card or Suggest button', async ({ page }) => {
  await open(page, scenario());
  await page.getByRole('group', { name: 'Task' }).getByRole('button', { name: 'Edit' }).click();
  await expect(card(page)).toHaveCount(0);
  await expect(suggestButton(page)).toHaveCount(0);
});

test('a switch left on by an engine without the check stays in Labs and can be turned off', async ({
  page,
}, testInfo) => {
  await openApp(page, { ...ready, settings: { ...ready.settings, suggestions: true } });
  await emit(page, 'native-menu-action', 'app.settings');
  const settings = page.getByRole('dialog', { name: 'Settings' });
  await settings.getByRole('tab', { name: 'Labs' }).click();
  const toggle = settings.getByRole('switch', { name: 'Suggestions' });
  await expect(toggle).toBeChecked();
  await shot(page, '12-labs-engine-without-check', testInfo);
  await toggle.uncheck();
  expect((await hostCalls(page, 'set_preference')).map((call) => call.args)).toContainEqual({
    name: 'suggestions',
    value: false,
  });
});

const QUICK = 'localsr_quick_x4_v1';
const patchScenario = (suggestions: NonNullable<Scenario['suggestions']> = {}): Scenario => ({
  ...scenario(suggestions),
  features: [
    ...(ready.features ?? []),
    'diagnosis',
    'fix_strength',
    'stage_params_and_masks',
    'patch_preview',
  ],
});

const patchBar = (page: Page) => page.getByRole('group', { name: 'Preview on photo' });
const patchChips = (page: Page) =>
  patchBar(page).getByRole('group', { name: 'Step the preview shows' });
const patchFrame = (page: Page) => page.getByTestId('patch-frame');

test('Preview opens the square with side B shown, and at 1024 switches to Viewer', async ({
  page,
}) => {
  await open(
    page,
    patchScenario({
      regions: [
        { x: 100, y: 100, size: 224, noise: 0.1, jpeg: 0.1 },
        { x: 960, y: 640, size: 224, noise: 0.95, jpeg: 0.1 },
      ],
    }),
  );
  await suggestButton(page).click();
  const previewButton = card(page).getByRole('button', { name: 'Preview' });
  await expect(previewButton).toBeVisible();
  await previewButton.click();

  await expect(patchBar(page)).toBeVisible();
  const compare = patchBar(page).getByRole('group', { name: 'Compare plans' });
  await expect(compare).toBeVisible();
  await expect(compare.getByRole('button', { name: 'A As set' })).toHaveAttribute(
    'aria-pressed',
    'false',
  );
  await expect(compare.getByRole('button', { name: 'B Suggested' })).toHaveAttribute(
    'aria-pressed',
    'true',
  );
  await expect
    .poll(async () =>
      (await hostCalls(page, 'request_patch_preview'))
        .map((c) => c.args as Record<string, unknown>)
        .filter((a) => a.slot === 'b'),
    )
    .toHaveLength(1);
  const reqB = (await hostCalls(page, 'request_patch_preview'))
    .map(
      (c) =>
        c.args as {
          slot: string;
          alternative?: string | null;
          replace?: unknown;
          region: { x: number; y: number };
        },
    )
    .find((a) => a.slot === 'b')!;
  expect(reqB.alternative).toMatch(/^ap-suggest-/);
  expect(reqB.replace).toBeNull();
  expect(reqB.region).toMatchObject({ x: 880, y: 560 });
});

test('the square can be moved while plans are compared, and both sides follow it', async ({
  page,
}, testInfo) => {
  // Hermes, 0.7.0 test app: after Preview on the recipe card the square could not be moved.
  await open(page, patchScenario());
  await suggestButton(page).click();
  await card(page).getByRole('button', { name: 'Preview' }).click();
  await expect(patchBar(page).getByRole('group', { name: 'Compare plans' })).toBeVisible();
  const controls = page.getByRole('group', { name: 'Preview square controls' });
  const move = controls.getByRole('button', { name: 'Drag handle to move preview square' });
  await expect(move).toBeVisible();
  // Below both rows of the bar, not under them.
  const handleTop = async () => (await controls.boundingBox())!.y;
  const barBottom = async () => {
    const bar = (await patchBar(page).boundingBox())!;
    return bar.y + bar.height;
  };
  await expect.poll(async () => (await handleTop()) >= (await barBottom())).toBe(true);
  // The comparison row shows either side and closes it; the square keeps only Move.
  await expect(controls.getByRole('switch')).toHaveCount(0);
  await expect(controls.getByRole('button', { name: 'Close preview' })).toHaveCount(0);
  const regions = async (slot: string) =>
    (await hostCalls(page, 'request_patch_preview'))
      .map((c) => c.args as { slot: string; region: { x: number; y: number } })
      .filter((a) => a.slot === slot)
      .map((a) => `${a.region.x},${a.region.y}`);
  await expect.poll(async () => (await regions('b')).length).toBeGreaterThan(0);
  const before = { a: (await regions('a')).at(-1), b: (await regions('b')).at(-1) };
  await move.focus();
  await page.keyboard.press('Shift+ArrowRight');
  await expect.poll(async () => (await regions('b')).at(-1)).not.toBe(before.b);
  await expect.poll(async () => (await regions('a')).at(-1)).not.toBe(before.a);
  await expect.poll(async () => (await regions('a')).at(-1)).toBe((await regions('b')).at(-1));
  await expect.poll(async () => (await handleTop()) >= (await barBottom())).toBe(true);
  if (SHOTS)
    await page.screenshot({ path: `${SHOTS}/autopilot-compare-move-${testInfo.project.name}.png` });
});

test('flipping shows the two pictures of the same square, and the row does not cover the first row at 1024', async ({
  page,
}) => {
  await open(page, patchScenario());
  await suggestButton(page).click();
  await card(page).getByRole('button', { name: 'Preview' }).click();
  await expect(patchBar(page)).toBeVisible();
  await expect(patchChips(page).getByRole('button')).toHaveText(['Original', 'Noise', '4×']);
  await expect(patchFrame(page).locator('img')).toHaveCount(1);
  const srcB = await patchFrame(page).locator('img').getAttribute('src');

  const firstRow = await patchBar(page).locator('.patch-bar-line').boundingBox();
  const compareRow = await patchBar(page).locator('.patch-bar-compare').boundingBox();
  const barBox = await patchBar(page).boundingBox();
  const frameBox = await patchFrame(page).boundingBox();
  expect(firstRow).toBeTruthy();
  expect(compareRow).toBeTruthy();
  expect(barBox).toBeTruthy();
  expect(frameBox).toBeTruthy();
  expect(compareRow!.y).toBeGreaterThanOrEqual(firstRow!.y + firstRow!.height - 1);
  expect(frameBox!.y).toBeGreaterThanOrEqual(barBox!.y + barBox!.height);

  await page.keyboard.press('x');
  await expect(patchChips(page).getByRole('button')).toHaveText(['Original', '4×']);
  const srcA = await patchFrame(page).locator('img').getAttribute('src');
  expect(srcA).toBeTruthy();
  expect(srcA).not.toBe(srcB);

  await page.keyboard.press('x');
  await expect(patchChips(page).getByRole('button')).toHaveText(['Original', 'Noise', '4×']);
  await expect(patchFrame(page).locator('img')).toHaveAttribute('src', srcB!);
});

test('a suggestion whose model is missing marks B, offers download, and enables Use B once done', async ({
  page,
}) => {
  await open(page, {
    ...patchScenario({ download: 464_000_000 }),
    installed: [QUICK],
    concurrentDownloads: true,
  });
  await suggestButton(page).click();
  await card(page).getByRole('button', { name: 'Preview' }).click();

  const compare = patchBar(page).getByRole('group', { name: 'Compare plans' });
  await expect(compare.getByRole('button', { name: 'A As set' })).toHaveText('A As set');
  const segB = compare.getByRole('button', { name: /B Suggested/ });
  await expect(segB).toHaveText(/B Suggested\s*· not complete/);
  await expect(segB).toHaveAttribute('title', 'NAFNet SIDD Width64 is not downloaded.');
  const useB = patchBar(page).getByRole('button', { name: 'Use B' });
  await expect(useB).toBeDisabled();
  await expect(useB).toHaveAttribute('title', 'Available when both sides show their last step.');
  await expect(patchBar(page).getByRole('button', { name: 'Keep A' })).toBeEnabled();

  const dl = patchBar(page).getByRole('button', { name: 'Download 464 MB and preview' });
  await expect(dl).toBeVisible();
  await dl.click();
  await finishDownload(page, NAFNET);

  await expect(segB).toHaveText('B Suggested');
  await expect(useB).toBeEnabled();
});

test('Keep A leaves the Fix list as it was; Use B ticks Noise and shows Custom recipe active', async ({
  page,
}) => {
  await open(page, patchScenario());
  await suggestButton(page).click();
  await card(page).getByRole('button', { name: 'Preview' }).click();
  const useB = patchBar(page).getByRole('button', { name: 'Use B' });
  await expect(useB).toBeEnabled();

  const squareControls = page.getByRole('group', { name: 'Preview square controls' });
  await patchBar(page).getByRole('button', { name: 'Keep A' }).click();
  await expect(patchBar(page)).toHaveCount(0);
  await expect(squareControls).toBeVisible();
  await expect(
    squareControls.getByRole('button', { name: 'Drag handle to move preview square' }),
  ).toBeFocused();
  await showPane(page, 'enhance');
  await expect(fix(page, 'Noise')).not.toBeChecked();
  await expect(card(page).getByRole('button', { name: 'Apply recipe' })).toBeVisible();

  await card(page).getByRole('button', { name: 'Preview' }).click();
  await expect(useB).toBeEnabled();
  await useB.click();
  await expect(patchBar(page)).toHaveCount(0);
  await expect(squareControls).toBeVisible();
  await expect(
    squareControls.getByRole('button', { name: 'Drag handle to move preview square' }),
  ).toBeFocused();
  await showPane(page, 'enhance');
  await expect(fix(page, 'Noise')).toBeChecked();
  await expect(card(page).getByText('Custom recipe active')).toBeVisible();
});
