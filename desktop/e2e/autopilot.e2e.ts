import { expect, test, type Page } from '@playwright/test';
import { chooseContent, contentButton, openApp, showPane } from './app';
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
// Use and Undo. The host is the fake one; its plan follows the scenario.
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

test('Suggestions off: no Suggest button or Custom recipe card is drawn', async ({ page }) => {
  await open(page, { ...scenario(), settings: { ...ready.settings, suggestions: false } });
  await expect(card(page)).toHaveCount(0);
  await expect(suggestButton(page)).toHaveCount(0);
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
  await expect(suggestButton(page)).toHaveCount(0);
  await emit(page, 'native-menu-action', 'app.settings');
  await expect(
    page.getByRole('dialog', { name: 'Settings' }).getByRole('tab', { name: 'Labs' }),
  ).toHaveCount(0);
});

test('Suggest is hidden when the engine lacks diagnosis even if the setting is on', async ({
  page,
}) => {
  await openApp(page, { ...ready, settings: { ...ready.settings, suggestions: true } });
  await expect(suggestButton(page)).toHaveCount(0);
});

test('Suggest checks the photo and shows Found and Custom recipe; nothing is ticked until Use', async ({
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

test('Use ticks the fix with its model; Undo puts it back', async ({ page }, testInfo) => {
  await open(page, scenario());
  await suggestButton(page).click();
  await card(page).getByRole('button', { name: 'Use' }).click();
  await expect(card(page).getByText('Custom recipe active')).toBeVisible();
  await expect(fix(page, 'Noise')).toBeChecked();
  await expect(card(page).getByRole('button', { name: 'Use' })).toHaveCount(0);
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
  await expect(card(page).getByRole('button', { name: 'Use' })).toHaveCount(0);
  await shot(page, '4-nothing-at-quick', testInfo);
});

test('a clean photo reads Looks clean, with no Use', async ({ page }) => {
  await open(page, scenario({ finding: 'none' }));
  await suggestButton(page).click();
  await expect(card(page).getByText('Looks clean')).toBeVisible();
  await expect(card(page).getByText(/No noise, blur or compression issues detected/)).toBeVisible();
  await expect(card(page).getByRole('button', { name: 'Use' })).toHaveCount(0);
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
  await chooseContent(page, /^Illustration/);
  await suggestButton(page).click();
  await expect(
    card(page).getByText('Content is set to Illustration. Suggestions are tuned for photos.'),
  ).toBeVisible();
  await expect(card(page).getByRole('button', { name: 'Check this photo' })).toHaveCount(0);
  await expect(card(page).getByRole('button', { name: 'Switch to Photo & suggest' })).toBeVisible();
  await shot(page, '6-not-offered', testInfo);
  await card(page).getByRole('button', { name: 'Switch to Photo & suggest' }).click();
  await expect(contentButton(page)).toHaveAccessibleName(/^Content, Photo/);
  await expect(card(page).getByText('Found: Strong noise')).toBeVisible();
});

test('switching content for Suggest keeps the chosen size', async ({ page }) => {
  await open(page, {
    ...scenario(),
    settings: { ...ready.settings, quality: 'best', suggestions: true, output_scale: 3 },
  });
  await chooseContent(page, /^Illustration/);
  await suggestButton(page).click();
  await card(page).getByRole('button', { name: 'Switch to Photo & suggest' }).click();
  await expect(contentButton(page)).toHaveAccessibleName(/^Content, Photo/);
  await expect(
    card(page).getByText('Size is 3×. Suggestions are measured at Same, 2× and 4×.'),
  ).toBeVisible();
  const saves = await hostCalls(page, 'save_settings');
  expect((saves.at(-1)?.args as { settings: { output_scale: number } }).settings.output_scale).toBe(
    3,
  );
});

test('switching content for Suggest keeps a custom pixel target', async ({ page }) => {
  const target_size = { kind: 'long_edge' as const, pixels: 5120 };
  await open(page, {
    ...scenario(),
    settings: {
      ...ready.settings,
      quality: 'best',
      suggestions: true,
      output_scale: 4,
      target_size,
    },
  });
  await chooseContent(page, /^Illustration/);
  await suggestButton(page).click();
  await card(page).getByRole('button', { name: 'Switch to Photo & suggest' }).click();
  await expect(contentButton(page)).toHaveAccessibleName(/^Content, Photo/);
  await expect(card(page).getByText('Found: Strong noise')).toBeVisible();
  const saves = await hostCalls(page, 'save_settings');
  const settings = (
    saves.at(-1)?.args as { settings: { output_scale: number; target_size: unknown } }
  ).settings;
  expect(settings).toMatchObject({ output_scale: 4, target_size });
});

test('a selected stock model is checked in Custom and the suggestion can be used and undone', async ({
  page,
}) => {
  await open(page, {
    ...scenario(),
    settings: {
      ...ready.settings,
      quality: 'custom',
      suggestions: true,
      selected_model_id: 'localsr_quick_x4_v1',
    },
  });
  await suggestButton(page).click();
  await expect(card(page).getByText('Found: Strong noise')).toBeVisible();
  await expect(card(page).getByRole('button', { name: 'Switch to Best & suggest' })).toHaveCount(0);
  await card(page).getByRole('button', { name: 'Use' }).click();
  await expect(fix(page, 'Noise')).toBeChecked();
  await card(page).getByRole('button', { name: 'Undo' }).click();
  await expect(fix(page, 'Noise')).not.toBeChecked();
});

test('an own file explains why Suggest offers a switch', async ({ page }) => {
  await open(page, {
    ...scenario(),
    settings: {
      ...ready.settings,
      quality: 'custom',
      suggestions: true,
      selected_model_id: '__custom__',
      custom_model_path: '/fake/own.safetensors',
    },
  });
  await suggestButton(page).click();
  await expect(
    card(page).getByText("Suggestions need one of LocalSR's models as the upscaler."),
  ).toBeVisible();
  await expect(card(page).getByRole('button', { name: 'Switch to Best & suggest' })).toBeVisible();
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
  await expect(card(page).getByText('Downloading the check model… 0%')).toBeVisible();
  expect(await hostCalls(page, 'download_model')).toHaveLength(1);
  expect(await hostCalls(page, 'request_diagnosis')).toHaveLength(0);
  await shot(page, '7-model-missing', testInfo);
});

test('the download shows its progress, then the photo is checked without a second click', async ({
  page,
}, testInfo) => {
  await open(page, missing());
  await suggestButton(page).click();
  await expect(card(page).getByText('Downloading the check model… 0%')).toBeVisible();
  await progressDownload(page, DIAGNOSIS, 42);
  await expect(card(page).getByText('Downloading the check model… 42%')).toBeVisible();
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
  await expect(card(page).getByText('Could not download the check model.')).toBeVisible();
  await shot(page, '10-download-failed', testInfo);
  await card(page).getByRole('button', { name: 'Try again' }).click();
  await expect(card(page).getByText(/^Downloading the check model… \d+%$/)).toBeVisible();
  await finishDownload(page, DIAGNOSIS);
  await expect(card(page).getByText('Found: Strong noise')).toBeVisible();
});

test('a refused Use reads Not used, with no instruction', async ({ page }, testInfo) => {
  await open(page, scenario({ refuseUse: true }));
  await suggestButton(page).click();
  await card(page).getByRole('button', { name: 'Use' }).click();
  const line = card(page).getByText('Not used: the photo or the settings changed.');
  await expect(line).toBeVisible();
  await expect(card(page).getByText(/Check again/)).toHaveCount(0);
  await expect(card(page).getByRole('button', { name: 'Use' })).toBeVisible();
  await shot(page, '11-not-used', testInfo);
});

test('Edit draws no Custom recipe card or Suggest button', async ({ page }) => {
  await open(page, scenario());
  await page.getByRole('radiogroup', { name: 'Task' }).getByRole('radio', { name: 'Edit' }).click();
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

const squareControls = (page: Page) => page.getByRole('group', { name: 'Preview square controls' });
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

  await expect(page.locator('.patch-bar')).toHaveCount(0);
  await expect(squareControls(page)).toBeVisible();
  // The square shows the suggestion; Original | Result compares it with the original, with no A/B.
  await expect(squareControls(page).getByRole('group', { name: 'Compare plans' })).toHaveCount(0);
  await expect(
    squareControls(page).getByRole('radiogroup', { name: 'Toggle enhanced preview' }),
  ).toBeVisible();
  await expect(squareControls(page).getByRole('button', { name: 'Use B' })).toHaveCount(0);
  await expect(squareControls(page).getByRole('button', { name: 'Keep A' })).toHaveCount(0);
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
  const controls = squareControls(page);
  await expect(controls).toBeVisible();
  await expect(controls.getByRole('group', { name: 'Compare plans' })).toHaveCount(0);
  const move = controls.getByRole('button', { name: 'Drag handle to move preview square' });
  await expect(move).toBeVisible();
  await expect(controls.getByRole('radiogroup', { name: 'Toggle enhanced preview' })).toBeVisible();
  await expect(controls.getByRole('button', { name: 'Close preview' })).toBeVisible();
  await expect(controls.getByRole('button', { name: 'Use B' })).toHaveCount(0);
  await expect(controls.getByRole('button', { name: 'Keep A' })).toHaveCount(0);
  await expect(page.locator('.patch-bar')).toHaveCount(0);

  // Pill stays fully below anything above the photo and fully inside the canvas.
  const expectPillClear = async () => {
    const pill = (await controls.boundingBox())!;
    const well = (await page.locator('.canvas-well').boundingBox())!;
    const header = (await page.locator('.preview-header').boundingBox())!;
    expect(pill && well && header).toBeTruthy();
    expect(pill.y).toBeGreaterThanOrEqual(header.y + header.height - 1);
    expect(pill.x).toBeGreaterThanOrEqual(well.x - 1);
    expect(pill.y).toBeGreaterThanOrEqual(well.y - 1);
    expect(pill.x + pill.width).toBeLessThanOrEqual(well.x + well.width + 1);
    expect(pill.y + pill.height).toBeLessThanOrEqual(well.y + well.height + 1);
  };
  await expectPillClear();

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
  await expectPillClear();
  if (SHOTS)
    await page.screenshot({ path: `${SHOTS}/autopilot-compare-move-${testInfo.project.name}.png` });
});

test('plan comparison uses the same square pill with no A/B and shows the progress pill under the square while B runs', async ({
  page,
}, testInfo) => {
  await open(page, {
    ...patchScenario(),
    installed: [QUICK, NAFNET, 'fbcnn_color', 'hat_s_x4'],
    patch: { delayMs: 600 },
  });
  await suggestButton(page).click();
  await card(page).getByRole('button', { name: 'Preview' }).click();

  const controls = squareControls(page);
  await expect(page.locator('.patch-bar')).toHaveCount(0);
  await expect(controls).toBeVisible();
  await expect(
    controls.getByRole('button', { name: 'Drag handle to move preview square' }),
  ).toBeVisible();
  const toggleGroup = controls.getByRole('radiogroup', { name: 'Toggle enhanced preview' });
  const resultRadio = toggleGroup.getByRole('radio', { name: 'Result' });
  await expect(toggleGroup).toBeVisible();
  await expect(controls.getByRole('group', { name: 'Compare plans' })).toHaveCount(0);
  await expect(controls.getByRole('button', { name: /^[AB] / })).toHaveCount(0);
  await expect(controls.getByRole('button', { name: 'Close preview' })).toBeVisible();
  await expect(controls.getByRole('button', { name: 'Use B' })).toHaveCount(0);
  await expect(controls.getByRole('button', { name: 'Keep A' })).toHaveCount(0);

  // Progress/status pill appears under the square while B runs.
  const loading = page.getByRole('status', { name: 'Previewing' });
  await expect(loading).toBeVisible();
  await expect(loading.locator('[role="progressbar"].patch-progress')).toHaveCount(1);
  const pillBox = (await controls.boundingBox())!;
  const statusBox = (await loading.boundingBox())!;
  const frameBox = (await patchFrame(page).boundingBox())!;
  expect(statusBox.y).toBeGreaterThan(pillBox.y + pillBox.height);
  expect(statusBox.y).toBeGreaterThanOrEqual(frameBox.y + frameBox.height - 40);

  // Wait for B to settle and capture plan-comparison screenshot.
  await expect(loading).toHaveCount(0);
  await expect(resultRadio).toBeEnabled();
  await expect(resultRadio).toHaveAttribute('aria-checked', 'true');
  await expect(patchFrame(page).locator('img')).toHaveCount(1);
  await page.mouse.move(0, 0);
  if (SHOTS)
    await page.screenshot({ path: `${SHOTS}/pt-plan-compare-${testInfo.project.name}.png` });

  // Model comparison from the library uses the same pill with Compare models + Use B.
  await showPane(page, 'enhance');
  await page
    .getByRole('region', { name: 'Upscale' })
    .getByRole('button', { name: /^Upscale model,/ })
    .click();
  await page
    .getByRole('group', { name: 'Upscale model options' })
    .getByRole('button', { name: /^All \d+ models…$/ })
    .click();
  const library = page.getByRole('dialog', { name: 'Model library' });
  await library.getByRole('button', { name: /^HAT-S ×4/ }).click();
  await library.getByRole('button', { name: 'Try on this photo' }).click();
  await expect(library).toHaveCount(0);
  await showPane(page, 'preview');
  await expect(controls.getByRole('radiogroup', { name: 'Compare models' })).toBeVisible();
  await expect(controls.getByRole('button', { name: 'Use B' })).toBeEnabled();
  await expect(controls.getByRole('button', { name: 'Keep A' })).toHaveCount(0);
  await expect(loading).toHaveCount(0);
  await expect(patchFrame(page).locator('img')).toHaveCount(1);
  await page.mouse.move(0, 0);
  if (SHOTS)
    await page.screenshot({ path: `${SHOTS}/pt-model-compare-${testInfo.project.name}.png` });
});

test('a suggestion shows in the square, Space and On/Off compare it with the original, X does nothing, and the pill stays inside the canvas', async ({
  page,
}) => {
  await open(page, patchScenario());
  await suggestButton(page).click();
  await card(page).getByRole('button', { name: 'Preview' }).click();
  const controls = squareControls(page);
  await expect(controls.getByRole('group', { name: 'Compare plans' })).toHaveCount(0);
  const toggleGroup = controls.getByRole('radiogroup', { name: 'Toggle enhanced preview' });
  const origRadio = toggleGroup.getByRole('radio', { name: 'Original' });
  const resultRadio = toggleGroup.getByRole('radio', { name: 'Result' });
  await expect(resultRadio).toBeEnabled();
  await expect(resultRadio).toHaveAttribute('aria-checked', 'true');
  await expect(patchFrame(page).locator('img')).toHaveCount(1);
  const srcB = await patchFrame(page).locator('img').getAttribute('src');
  // The suggestion's own picture (slot b), not the As-set one.
  const lastB = (await hostCalls(page, 'request_patch_preview'))
    .map((c) => c.args as { slot: string })
    .filter((a) => a.slot === 'b');
  expect(lastB.length).toBeGreaterThan(0);

  const pillBox = (await controls.boundingBox())!;
  const wellBox = (await page.locator('.canvas-well').boundingBox())!;
  const headerBox = (await page.locator('.preview-header').boundingBox())!;
  expect(pillBox.x).toBeGreaterThanOrEqual(wellBox.x - 1);
  expect(pillBox.x + pillBox.width).toBeLessThanOrEqual(wellBox.x + wellBox.width + 1);
  expect(pillBox.y).toBeGreaterThanOrEqual(headerBox.y + headerBox.height - 1);

  // X flipped A/B before; with no A/B it does nothing.
  await page.locator('.preview-pane .canvas-well').hover();
  await page.keyboard.press('x');
  await expect(patchFrame(page).locator('img')).toHaveAttribute('src', srcB!);
  await expect(resultRadio).toHaveAttribute('aria-checked', 'true');

  // Space shows the original, and Space again the suggestion.
  await page.keyboard.press('Space');
  await expect(origRadio).toHaveAttribute('aria-checked', 'true');
  await expect(patchFrame(page).locator('img')).toHaveCount(0);
  await page.keyboard.press('Space');
  await expect(resultRadio).toHaveAttribute('aria-checked', 'true');
  await expect(patchFrame(page).locator('img')).toHaveAttribute('src', srcB!);
});

test('a suggestion whose model is missing offers download under the square, and shows the suggestion once done', async ({
  page,
}) => {
  await open(page, {
    ...patchScenario({ download: 464_000_000 }),
    installed: [QUICK],
    concurrentDownloads: true,
  });
  await suggestButton(page).click();
  await card(page).getByRole('button', { name: 'Preview' }).click();

  await expect(squareControls(page)).toBeVisible();
  await expect(squareControls(page).getByRole('group', { name: 'Compare plans' })).toHaveCount(0);
  await expect(squareControls(page).getByRole('button', { name: 'Use B' })).toHaveCount(0);
  await expect(squareControls(page).getByRole('button', { name: 'Keep A' })).toHaveCount(0);

  await expect(page.getByRole('group', { name: 'Model download' })).toHaveCount(0);
  await expect(page.locator('.patch-status-pill[role="status"]')).toContainText(
    'is not downloaded.',
  );
  const dl = page.locator('.foot-preview-btn');
  await expect(dl).toHaveText('Download 464 MB, then preview');
  await dl.click();
  await finishDownload(page, NAFNET);

  await expect(patchFrame(page).locator('img')).toHaveCount(1);
});

test('Close ends a plan comparison without changing fixes; Use on the card ticks Noise and ends the comparison', async ({
  page,
}) => {
  await open(page, patchScenario());
  await suggestButton(page).click();
  await card(page).getByRole('button', { name: 'Preview' }).click();
  const controls = squareControls(page);
  const cardPreview = card(page).getByRole('button', { name: 'Preview' });
  await expect(controls).toBeVisible();
  await expect(cardPreview).toHaveAttribute('aria-pressed', 'true');

  await controls.getByRole('button', { name: 'Close preview' }).click();
  await expect(controls).toHaveCount(0);
  await showPane(page, 'enhance');
  await expect(fix(page, 'Noise')).not.toBeChecked();
  await expect(card(page).getByRole('button', { name: 'Use' })).toBeVisible();

  await cardPreview.click();
  await expect(controls).toBeVisible();
  await showPane(page, 'enhance');
  await expect(cardPreview).toHaveAttribute('aria-pressed', 'true');
  const cancelsBefore = (await hostCalls(page, 'cancel_patch_preview')).length;
  await card(page).getByRole('button', { name: 'Use' }).click();
  await expect(fix(page, 'Noise')).toBeChecked();
  await expect(card(page).getByText('Custom recipe active')).toBeVisible();
  await showPane(page, 'preview');
  await expect(controls).toBeVisible();
  // The comparison ended: the suggestion's slot is let go.
  await expect
    .poll(async () =>
      (await hostCalls(page, 'cancel_patch_preview'))
        .slice(cancelsBefore)
        .map((c) => (c.args as { slot?: string }).slot),
    )
    .toContain('b');
});

test('Why this plan opens by keyboard and is remembered after restart', async ({
  page,
}, testInfo) => {
  const { explanation, quicker } = await import('./apx-fixture');
  await open(page, { ...scenario({ explain: explanation, alternatives: [quicker] }), photos: 2 });
  await suggestButton(page).click();
  const toggle = card(page).getByRole('button', { name: /Why this plan/ });
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await shot(page, 'suggest-why-closed', testInfo);
  await toggle.focus();
  await page.keyboard.press('Enter');
  await expect(toggle).toHaveAttribute('aria-expanded', 'true');
  await expect(card(page)).toContainText('It helped in 8 of 9 test photos like this.');
  await expect(card(page)).toContainText('about 3 min instead of 1 min');
  await shot(page, 'suggest-why-open', testInfo);
  await shot(page, 'suggest-instead-quicker', testInfo);
  await showPane(page, 'media');
  await page.getByRole('button', { name: /^Alpine lake 2\.jpg/ }).click();
  await showPane(page, 'enhance');
  await suggestButton(page).click();
  await expect(card(page).getByRole('button', { name: /Why this plan/ })).toHaveAttribute(
    'aria-expanded',
    'true',
  );
  await page.reload();
  await showPane(page, 'enhance');
  await suggestButton(page).click();
  await expect(card(page).getByRole('button', { name: /Why this plan/ })).toHaveAttribute(
    'aria-expanded',
    'true',
  );
});

test('Quicker Use switches to Quick and Undo restores the preset', async ({ page }) => {
  const { explanation, quicker } = await import('./apx-fixture');
  await open(page, {
    ...scenario({ explain: explanation, alternatives: [quicker] }),
    settings: {
      ...ready.settings,
      selected_model_id: 'realplksr_nomoswebphoto_x4',
      quality: 'best',
      suggestions: true,
    },
  });
  await suggestButton(page).click();
  const modelBefore = await page.locator('.upscale-model-name-text').textContent();
  await card(page).getByRole('button', { name: 'Use the quicker plan' }).click();
  await expect(page.locator('.upscale-model-name-text')).not.toHaveText(modelBefore ?? '');
  expect((await hostCalls(page, 'use_suggestion')).at(-1)?.args.planId).toBe('quicker-1');
  await expect(card(page).getByText('Quicker plan in use')).toBeVisible();
  await expect(
    page.getByRole('radiogroup', { name: 'Preset' }).getByRole('radio', { name: 'Quick' }),
  ).toHaveAttribute('aria-checked', 'true');
  await card(page).getByRole('button', { name: 'Undo' }).click();
  await expect(
    page.getByRole('radiogroup', { name: 'Preset' }).getByRole('radio', { name: 'Best' }),
  ).toHaveAttribute('aria-checked', 'true');
  await expect(card(page).getByText('Quicker plan in use')).toHaveCount(0);
  await expect(fix(page, 'Noise')).not.toBeChecked();
  await expect(page.locator('.upscale-model-name-text')).toHaveText(modelBefore ?? '');
});

test('Quicker refuses a stale ID and refreshes the plan', async ({ page }) => {
  const { quicker } = await import('./apx-fixture');
  await open(page, scenario({ alternatives: [quicker], refuseUse: true }));
  await suggestButton(page).click();
  const before = (await hostCalls(page, 'get_snapshot_changes')).length;
  await card(page).getByRole('button', { name: 'Use the quicker plan' }).click();
  await expect(card(page).getByText('Not used: the photo or the settings changed.')).toBeVisible();
  expect((await hostCalls(page, 'get_snapshot_changes')).length).toBeGreaterThan(before);
});

test('rough Quicker uses a ratio', async ({ page }) => {
  const { quicker } = await import('./apx-fixture');
  await open(
    page,
    scenario({
      alternatives: [{ ...quicker, estimate: { ...quicker.estimate, source: 'catalog' } }],
    }),
  );
  await suggestButton(page).click();
  await expect(card(page)).toContainText('about 5 times as fast · rough estimate');
});

test('Preview the quicker plan sends its own ID in slot B', async ({ page }) => {
  const { quicker } = await import('./apx-fixture');
  await open(page, patchScenario({ alternatives: [quicker] }));
  await suggestButton(page).click();
  await card(page).getByRole('button', { name: 'Preview the quicker plan' }).click();
  await expect
    .poll(async () =>
      (await hostCalls(page, 'request_patch_preview')).some(
        (call) => call.args.slot === 'b' && call.args.alternative === 'quicker-1',
      ),
    )
    .toBe(true);
});

test('Quicker is hidden for video even when an old or malformed host offers it', async ({
  page,
}) => {
  const { quicker } = await import('./apx-fixture');
  await open(page, { ...scenario({ alternatives: [quicker] }), video: true, task: 'video' });
  await suggestButton(page).click();
  await expect(card(page).getByRole('button', { name: 'Use the quicker plan' })).toHaveCount(0);
});

test('Look is hidden for old host, measured no-rule, and video', async ({ page }) => {
  await open(page, scenario());
  await suggestButton(page).click();
  await expect(card(page).getByRole('radiogroup', { name: 'Look' })).toHaveCount(0);

  await open(page, scenario({ lookAvailable: false }));
  await suggestButton(page).click();
  await expect(card(page).getByRole('radiogroup', { name: 'Look' })).toHaveCount(0);

  await open(page, { ...scenario({ lookAvailable: true }), video: true, task: 'video' });
  await suggestButton(page).click();
  await expect(card(page).getByRole('radiogroup', { name: 'Look' })).toHaveCount(0);
});

test('Look negatives keep the remembered choice without offering a More detail plan', async ({
  page,
}) => {
  const negativeNotes = [
    { code: 'faces', args: { count: 1 } },
    { code: 'text', args: { level: 'clear', line_count: 2, source: 'dbnet' } },
    { code: 'film_grain', args: {} },
    { code: 'old_scan', args: {} },
    { code: 'monochrome', args: {} },
    { code: 'bright', args: { median_luma: 220 } },
    { code: 'astro', args: { dark_share: 0.7, blurred_crops: 6, sharp_crops: 0 } },
    { code: 'device', args: { device: 'cpu' } },
    { code: 'memory', args: { needs_mb: 16384, has_mb: 8192, shared_memory: true } },
    { code: 'face_detector_missing', args: { source: 'haar' } },
    { code: 'text_detector_missing', args: {} },
    { code: 'look_evidence_missing', args: { field: 'lowlight' } },
  ];
  await open(page, {
    ...scenario({ lookAvailable: false, notes: negativeNotes }),
    settings: {
      ...ready.settings,
      quality: 'best',
      suggestions: true,
      suggest_look: 'more_detail',
    },
  });
  await suggestButton(page).click();
  const look = card(page).getByRole('radiogroup', { name: 'Look' });
  await expect(look.getByRole('radio')).toHaveText(['Natural', 'More detail']);
  await expect(look.getByRole('radio', { name: 'More detail' })).toHaveAttribute(
    'aria-checked',
    'true',
  );
  await expect(
    card(page).getByRole('button', { name: 'Use the plan with more detail' }),
  ).toHaveCount(0);
  await expect(card(page).getByRole('button', { name: 'Use' })).toBeVisible();
});

test('Look More detail at Best remembers setting, shows Updating…, Labs warning, Use without download, applied card, and Undo', async ({
  page,
}) => {
  const { moreDetail, quicker } = await import('./apx-fixture');
  await open(page, {
    ...scenario({
      lookAvailable: true,
      alternatives: [quicker],
      moreDetail,
      lookDelayMs: 120,
    }),
    features: [
      ...(ready.features ?? []),
      'diagnosis',
      'fix_strength',
      'stage_params_and_masks',
      'image_kandinsky_sr',
    ],
    settings: {
      ...ready.settings,
      selected_model_id: 'realplksr_nomoswebphoto_x4',
      quality: 'best',
      suggestions: true,
    },
  });
  await suggestButton(page).click();
  const look = card(page).getByRole('radiogroup', { name: 'Look' });
  await expect(look.getByRole('radio', { name: 'Natural' })).toHaveAttribute(
    'aria-checked',
    'true',
  );
  await expect(card(page).getByRole('button', { name: 'Use the quicker plan' })).toBeVisible();
  await expect(
    card(page).getByRole('button', { name: 'Use the plan with more detail' }),
  ).toHaveCount(0);

  await look.getByRole('radio', { name: 'More detail' }).click();
  await expect(card(page).getByText('Updating…')).toBeVisible();
  await expect(look.getByRole('radio', { name: 'More detail' })).toHaveAttribute(
    'aria-checked',
    'true',
  );
  await expect(card(page).getByText('Updating…')).toHaveCount(0);
  await expect(card(page)).toContainText('More detail · about 14 min · estimate · 4.4 GB download');
  await expect(card(page).locator('.instead .pill.labs')).toHaveText('Labs');
  await expect(card(page)).toContainText(
    'Kandinsky ImageSR 2.0 Q8 redraws fine detail. It is not recovered from the photo.',
  );
  expect(await hostCalls(page, 'download_model')).toHaveLength(0);

  const saves = await hostCalls(page, 'save_settings');
  expect(
    (saves.at(-1)?.args as { settings: { suggest_look?: string } }).settings.suggest_look,
  ).toBe('more_detail');

  // Independent alternative selection: Quicker and More detail sit in order under Instead.
  const altButtons = card(page)
    .locator('.instead')
    .getByRole('button', { name: /^Use the / });
  await expect(altButtons).toHaveCount(2);
  await expect(altButtons.nth(0)).toHaveAccessibleName('Use the quicker plan');
  await expect(altButtons.nth(1)).toHaveAccessibleName('Use the plan with more detail');

  await card(page).getByRole('button', { name: 'Use the plan with more detail' }).click();
  expect((await hostCalls(page, 'use_suggestion')).at(-1)?.args.planId).toBe('more-detail-1');
  expect(await hostCalls(page, 'download_model')).toHaveLength(0);
  await expect(card(page).getByText('In use', { exact: true })).toBeVisible();
  await expect(card(page).getByText('More detail in use · redraws fine detail')).toBeVisible();
  await expect(
    page.getByRole('radiogroup', { name: 'Method' }).getByRole('radio', { name: 'Redraw' }),
  ).toHaveAttribute('aria-checked', 'true');
  await expect(
    page.getByRole('radiogroup', { name: 'Creativity' }).getByRole('radio', { name: 'Faithful' }),
  ).toHaveAttribute('aria-checked', 'true');
  await expect(page.getByRole('button', { name: /Download 4\.4 GB, then upscale/ })).toBeVisible();

  await card(page).getByRole('button', { name: 'Undo' }).click();
  await expect(card(page).getByText('More detail in use · redraws fine detail')).toHaveCount(0);
  await expect(
    page.getByRole('radiogroup', { name: 'Method' }).getByRole('radio', { name: 'Faithful' }),
  ).toHaveAttribute('aria-checked', 'true');
  await expect(page.locator('.upscale-model-name-text')).toContainText('NomosWebPhoto');
});

test('More detail supports Preview before Use and retains Preview after Use', async ({ page }) => {
  const { moreDetail, quicker } = await import('./apx-fixture');
  await open(page, {
    ...patchScenario({
      lookAvailable: true,
      alternatives: [quicker],
      moreDetail,
    }),
    features: [
      ...(ready.features ?? []),
      'diagnosis',
      'fix_strength',
      'stage_params_and_masks',
      'patch_preview',
      'image_kandinsky_sr',
    ],
    installed: [...(ready.installed ?? []), NAFNET, 'fbcnn_color', 'kandinsky_imagesr_2_q8'],
    settings: {
      ...ready.settings,
      selected_model_id: 'realplksr_nomoswebphoto_x4',
      quality: 'best',
      suggestions: true,
      suggest_look: 'more_detail',
    },
  });
  await suggestButton(page).click();
  await card(page).getByRole('button', { name: 'Preview the plan with more detail' }).click();
  await expect
    .poll(async () =>
      (await hostCalls(page, 'request_patch_preview')).some(
        (call) => call.args.slot === 'b' && call.args.alternative === 'more-detail-1',
      ),
    )
    .toBe(true);

  await showPane(page, 'enhance');
  await card(page).getByRole('button', { name: 'Use the plan with more detail' }).click();
  await expect(card(page).getByText('More detail in use · redraws fine detail')).toBeVisible();
  const seeOnPhoto = page.getByRole('button', { name: 'See it on this photo' });
  await expect(seeOnPhoto).toBeVisible();
  await seeOnPhoto.click();
  await expect(squareControls(page)).toBeVisible();
  await expect
    .poll(async () =>
      (await hostCalls(page, 'request_patch_preview')).some(
        (call) =>
          call.args.slot === 'a' &&
          !call.args.alternative &&
          (call.args.input as { model_id?: string }).model_id === 'kandinsky_imagesr_2_q8',
      ),
    )
    .toBe(true);
});

test('More detail refuses a stale ID and refreshes the plan', async ({ page }) => {
  const { moreDetail } = await import('./apx-fixture');
  await open(page, {
    ...scenario({ lookAvailable: true, moreDetail, refuseUse: true }),
    settings: {
      ...ready.settings,
      quality: 'best',
      suggestions: true,
      suggest_look: 'more_detail',
    },
  });
  await suggestButton(page).click();
  const before = (await hostCalls(page, 'get_snapshot_changes')).length;
  await card(page).getByRole('button', { name: 'Use the plan with more detail' }).click();
  await expect(card(page).getByText('Not used: the photo or the settings changed.')).toBeVisible();
  expect((await hostCalls(page, 'get_snapshot_changes')).length).toBeGreaterThan(before);
});

test('Look at Quick hides More detail row and notes Best requirement in Look tip; over-20-minute tip adapts', async ({
  page,
}) => {
  const { slowMoreDetail, quicker } = await import('./apx-fixture');
  await open(page, {
    ...scenario({ lookAvailable: true, moreDetailTooSlow: slowMoreDetail }),
    settings: {
      ...ready.settings,
      quality: 'quick',
      suggestions: true,
      suggest_look: 'more_detail',
    },
  });
  await suggestButton(page).click();
  await expect(
    card(page).getByRole('button', { name: 'Use the plan with more detail' }),
  ).toHaveCount(0);
  await card(page).getByRole('button', { name: 'About Look' }).click();
  await expect(card(page).locator('#help-look')).toContainText(
    'Plans that redraw detail are offered with Preset on Best.',
  );

  await open(page, {
    ...scenario({
      lookAvailable: true,
      alternatives: [quicker],
      moreDetailTooSlow: slowMoreDetail,
    }),
    settings: {
      ...ready.settings,
      quality: 'best',
      suggestions: true,
      suggest_look: 'more_detail',
    },
  });
  await suggestButton(page).click();
  await expect(
    card(page).getByRole('button', { name: 'Use the plan with more detail' }),
  ).toHaveCount(0);
  await card(page).getByRole('button', { name: 'About Instead' }).click();
  await expect(card(page).locator('#help-instead')).toContainText(
    'A plan with more detail would take about 42 min here, so it is not offered.',
  );

  await open(page, {
    ...scenario({ lookAvailable: true, moreDetailTooSlow: slowMoreDetail }),
    settings: {
      ...ready.settings,
      quality: 'best',
      suggestions: true,
      suggest_look: 'more_detail',
    },
  });
  await suggestButton(page).click();
  await expect(card(page).locator('.instead')).toHaveCount(0);
  await card(page).getByRole('button', { name: 'About Look' }).click();
  await expect(card(page).locator('#help-look')).toContainText(
    'A plan with more detail would take about 42 min here, so it is not offered.',
  );
});

test('Look keyboard navigation switches options with arrow keys and reaches More detail Use', async ({
  page,
}) => {
  const { moreDetail } = await import('./apx-fixture');
  await open(page, {
    ...scenario({ lookAvailable: true, moreDetail }),
    settings: { ...ready.settings, quality: 'best', suggestions: true },
  });
  await suggestButton(page).click();
  const natural = card(page).getByRole('radio', { name: 'Natural' });
  await natural.focus();
  await page.keyboard.press('ArrowRight');
  await expect(card(page).getByRole('radio', { name: 'More detail' })).toHaveAttribute(
    'aria-checked',
    'true',
  );
  const useMoreDetail = card(page).getByRole('button', { name: 'Use the plan with more detail' });
  await expect(useMoreDetail).toBeVisible();
  await useMoreDetail.focus();
  await page.keyboard.press('Enter');
  await expect(card(page).getByText('More detail in use · redraws fine detail')).toBeVisible();
});

test('Strict Look is available without More detail and survives a re-check', async ({ page }) => {
  await open(page, scenario({ faithfulAvailable: true, lookAvailable: false, delayMs: 300 }));
  await suggestButton(page).click();
  const look = card(page).getByRole('radiogroup', { name: 'Look' });
  await expect(look.getByRole('radio')).toHaveText(['Strict', 'Natural']);
  await look.getByRole('radio', { name: 'Strict' }).click();
  await expect(look.getByRole('radio', { name: 'Strict' })).toHaveAttribute('aria-checked', 'true');
  const [check] = await hostCalls(page, 'request_diagnosis');
  await page.evaluate(
    (args) => window.__TAURI_INTERNALS__.invoke('request_diagnosis', args),
    check.args,
  );
  await expect(look).toHaveCount(0);
  await expect(look.getByRole('radio', { name: 'Strict' })).toHaveAttribute('aria-checked', 'true');
  expect(await hostCalls(page, 'request_diagnosis')).toHaveLength(2);
});

test('Strict Look keyboard navigation wraps through all three choices', async ({ page }) => {
  await open(page, scenario({ faithfulAvailable: true, lookAvailable: true }));
  await suggestButton(page).click();
  const look = card(page).getByRole('radiogroup', { name: 'Look' });
  await expect(look.getByRole('radio')).toHaveText(['Strict', 'Natural', 'More detail']);
  await look.getByRole('radio', { name: 'Natural' }).focus();
  for (const name of ['Strict', 'More detail', 'Natural']) {
    await page.keyboard.press('ArrowLeft');
    const radio = look.getByRole('radio', { name });
    await expect(radio).toBeFocused();
    await expect(radio).toHaveAttribute('aria-checked', 'true');
  }
});

test('Strict Look renders its time comparison and damaged-photo copy, then applies and undoes', async ({
  page,
}) => {
  const { quicker, slowMoreDetail } = await import('./apx-fixture');
  await open(
    page,
    scenario({
      faithfulAvailable: true,
      strictTiming: { strict: slowMoreDetail, natural: quicker.estimate },
    }),
  );
  await suggestButton(page).click();
  const look = card(page).getByRole('radiogroup', { name: 'Look' });
  await look.getByRole('radio', { name: 'Strict' }).click();
  await expect(card(page).getByText('Slower · about 42 min instead of 2 min')).toBeVisible();
  await expect(
    card(page).getByText(/Strict leaves damaged photos softer than Natural/),
  ).toBeVisible();
  await expect(card(page).getByText('Look: Strict. The suggestion was updated.')).toBeAttached();
  await card(page).getByRole('button', { name: 'Use', exact: true }).click();
  await expect(card(page).getByText('Strict in use · no added texture')).toBeVisible();
  await card(page).getByRole('button', { name: 'Undo' }).click();
  await expect(look.getByRole('radio', { name: 'Strict' })).toHaveAttribute('aria-checked', 'true');
});

for (const appearance of ['light', 'dark'] as const) {
  test(`Strict Look segment in ${appearance} @visual`, async ({ page }, testInfo) => {
    await open(page, {
      ...scenario({ faithfulAvailable: true, lookAvailable: true }),
      settings: { ...ready.settings, quality: 'best', suggestions: true, appearance },
    });
    await suggestButton(page).click();
    const segment = card(page).getByRole('radiogroup', { name: 'Look' });
    await expect(segment.getByRole('radio')).toHaveText(['Strict', 'Natural', 'More detail']);
    await expect(segment).toHaveScreenshot(`suggest-look-strict-${appearance}.png`);
    if (SHOTS) {
      await segment.screenshot({
        path: `${SHOTS}/suggest-look-strict-${appearance}-${testInfo.project.name}.png`,
      });
    }
  });

  test(`Why and Quicker in ${appearance} @visual`, async ({ page }, testInfo) => {
    const { explanation, quicker } = await import('./apx-fixture');
    await open(page, {
      ...scenario({ explain: explanation, alternatives: [quicker] }),
      settings: { ...ready.settings, quality: 'best', suggestions: true, appearance },
    });
    await suggestButton(page).click();
    await expect(card(page)).toHaveScreenshot(`suggest-why-closed-${appearance}.png`);
    await shot(page, `suggest-why-closed-${appearance}`, testInfo);
    await card(page)
      .getByRole('button', { name: /Why this plan/ })
      .click();
    await expect(card(page)).toHaveScreenshot(`suggest-why-open-${appearance}.png`);
    await shot(page, `suggest-why-open-${appearance}`, testInfo);
    await expect(card(page).locator('.instead')).toHaveScreenshot(
      `suggest-instead-quicker-${appearance}.png`,
    );
    await shot(page, `suggest-instead-quicker-${appearance}`, testInfo);
  });

  test(`Look More detail and both Instead rows in ${appearance} @visual`, async ({
    page,
  }, testInfo) => {
    const { explanation, moreDetail, quicker } = await import('./apx-fixture');
    await open(page, {
      ...scenario({
        explain: explanation,
        lookAvailable: true,
        alternatives: [quicker],
        moreDetail,
      }),
      settings: {
        ...ready.settings,
        quality: 'best',
        suggestions: true,
        suggest_look: 'more_detail',
        appearance,
      },
    });
    await suggestButton(page).click();
    await expect(card(page)).toHaveScreenshot(`suggest-look-more-detail-${appearance}.png`);
    await shot(page, `suggest-look-more-detail-${appearance}`, testInfo);
    await expect(card(page).locator('.instead')).toHaveScreenshot(
      `suggest-instead-both-${appearance}.png`,
    );
    await shot(page, `suggest-instead-both-${appearance}`, testInfo);
  });

  test(`Both Instead rows in colour-blind ${appearance} @visual`, async ({ page }, testInfo) => {
    const { explanation, moreDetail, quicker } = await import('./apx-fixture');
    await open(page, {
      ...scenario({
        explain: explanation,
        lookAvailable: true,
        alternatives: [quicker],
        moreDetail,
      }),
      settings: {
        ...ready.settings,
        quality: 'best',
        suggestions: true,
        suggest_look: 'more_detail',
        appearance,
        colour_blind_palette: true,
      },
    });
    await suggestButton(page).click();
    await expect(card(page).locator('.instead')).toHaveScreenshot(
      `suggest-instead-both-cb-${appearance}.png`,
    );
    await shot(page, `suggest-instead-both-cb-${appearance}`, testInfo);
  });
}

test('colour offer on a black-and-white photo: add, use, undo', async ({ page }) => {
  await open(
    page,
    scenario({
      offers: [{ step: 'colour', code: 'monochrome', args: {} }],
    }),
  );
  await suggestButton(page).click();
  await expect(card(page).getByText('Also possible')).toBeVisible();
  await expect(card(page).getByText('Colour · black-and-white photo')).toBeVisible();
  await expect(fix(page, 'Colour')).not.toBeChecked();

  await card(page).getByRole('button', { name: 'Add Colour' }).click();
  await expect(card(page).getByText('+ Colour')).toBeVisible();
  await expect(fix(page, 'Colour')).not.toBeChecked();

  await card(page).getByRole('button', { name: 'Use' }).click();
  await expect(fix(page, 'Noise')).toBeChecked();
  await expect(fix(page, 'Colour')).toBeChecked();
  expect((await hostCalls(page, 'use_suggestion')).at(-1)?.args).toMatchObject({
    offers: ['colour'],
  });

  await card(page).getByRole('button', { name: 'Undo' }).click();
  await expect(fix(page, 'Colour')).not.toBeChecked();
  await expect(fix(page, 'Noise')).not.toBeChecked();
});
