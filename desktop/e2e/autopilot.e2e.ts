import { expect, test, type Page } from '@playwright/test';
import { openApp, showPane } from './app';
import { emit, hostCalls, type Scenario } from './fake-host';
import { ready } from './fixtures';

// Suggestions (Settings › Labs): the check on a click, Found and Suggested, Use and Undo
// (docs/design/autopilot.md, 4.1 and 4.3). The host is the fake one; its plan follows the
// scenario, and the screenshots go to the notes folder.
const SHOTS = '/Users/hermesheiniger/Projects/LocalSR/Notes/070-work/gui-build/autopilot';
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

const rows = (page: Page) => page.getByRole('group', { name: 'Suggestions' });
const fix = (page: Page, name: string) =>
  page.getByRole('group', { name: 'Fix' }).getByRole('checkbox', { name, exact: true });
const shot = async (page: Page, name: string, testInfo: { project: { name: string } }) =>
  page.screenshot({ path: `${SHOTS}/${name}-${testInfo.project.name}.png` });

test('Suggestions off: neither line is drawn', async ({ page }) => {
  await open(page, { ...scenario(), settings: { ...ready.settings, suggestions: false } });
  await expect(rows(page)).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Check this photo' })).toHaveCount(0);
});

test('the Labs switch turns Suggestions on, and an engine without the check has no Labs', async ({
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
  await expect(page.getByRole('button', { name: 'Check this photo' })).toBeVisible();
});

test('without the check in the engine there is no Labs tab', async ({ page }) => {
  await openApp(page, { ...ready, settings: { ...ready.settings, suggestions: false } });
  await emit(page, 'native-menu-action', 'app.settings');
  await expect(
    page.getByRole('dialog', { name: 'Settings' }).getByRole('tab', { name: 'Labs' }),
  ).toHaveCount(0);
});

test('Check this photo, then Found and Suggested; nothing is ticked until Use', async ({
  page,
}, testInfo) => {
  await open(page, scenario({ download: 464_000_000 }));
  await expect(rows(page).getByText('Found')).toBeVisible();
  await shot(page, '1-not-checked', testInfo);
  await rows(page).getByRole('button', { name: 'Check this photo' }).click();
  await expect(rows(page).getByText('Strong noise')).toBeVisible();
  await expect(rows(page).getByText(/^Tick Noise · .* · Full$/)).toBeVisible();
  await expect(rows(page).getByText(/464 MB download/)).toBeVisible();
  await expect(fix(page, 'Noise')).not.toBeChecked();
  await shot(page, '2-found-suggested', testInfo);
  expect(await hostCalls(page, 'request_diagnosis')).toHaveLength(1);
  expect(await hostCalls(page, 'use_suggestion')).toHaveLength(0);
});

test('Use ticks the fix with its model; Undo puts it back', async ({ page }, testInfo) => {
  await open(page, scenario());
  await rows(page).getByRole('button', { name: 'Check this photo' }).click();
  await rows(page).getByRole('button', { name: 'Use' }).click();
  await expect(rows(page).getByText('In use for this photo')).toBeVisible();
  await expect(fix(page, 'Noise')).toBeChecked();
  await expect(rows(page).getByRole('button', { name: 'Use' })).toHaveCount(0);
  await shot(page, '3-in-use', testInfo);
  // The suggestion's model stays when another fix is ticked (4.3): a tick chooses models again.
  const noiseRow = fix(page, 'Noise').locator('../..');
  const model = await noiseRow.locator('.fix-value-name, .fix-value').first().textContent();
  await fix(page, 'JPEG artifacts').check();
  await expect(noiseRow.locator('.fix-value-name, .fix-value').first()).toHaveText(model ?? '');
  await rows(page).getByRole('button', { name: 'Undo' }).click();
  await expect(rows(page).getByText('In use for this photo')).toHaveCount(0);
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
  await rows(page).getByRole('button', { name: 'Check this photo' }).click();
  await expect(rows(page).getByText('No extra fix at Quick, Best would tick Noise')).toBeVisible();
  await expect(rows(page).getByRole('button', { name: 'Use' })).toHaveCount(0);
  await shot(page, '4-nothing-at-quick', testInfo);
});

test('a clean photo reads No confident finding, with no Suggested', async ({ page }) => {
  await open(page, scenario({ finding: 'none' }));
  await rows(page).getByRole('button', { name: 'Check this photo' }).click();
  await expect(rows(page).getByText('No confident finding')).toBeVisible();
  await expect(rows(page).getByText('Suggested')).toHaveCount(0);
});

test('a failed check offers Try again; a refused one says what the host said', async ({
  page,
}, testInfo) => {
  await open(page, scenario({ fail: true }));
  await rows(page).getByRole('button', { name: 'Check this photo' }).click();
  await expect(rows(page).getByText('Could not check this photo.')).toBeVisible();
  await shot(page, '5-failed', testInfo);
  await expect(rows(page).getByRole('button', { name: 'Try again' })).toBeVisible();
});

test('a check the host refuses shows its sentence', async ({ page }) => {
  await open(
    page,
    scenario({ reject: 'A job is running on the CPU. Check this photo when it has finished.' }),
  );
  await rows(page).getByRole('button', { name: 'Check this photo' }).click();
  await expect(rows(page).getByRole('alert')).toContainText('A job is running on the CPU');
});

test('settings the check does not cover read Not offered', async ({ page }, testInfo) => {
  await open(page, scenario());
  await page.getByRole('radio', { name: 'Illustration' }).click();
  await expect(rows(page).getByText(/^Not offered: /)).toBeVisible();
  await expect(rows(page).getByRole('button', { name: 'Check this photo' })).toHaveCount(0);
  await shot(page, '6-not-offered', testInfo);
  await page.getByRole('radio', { name: 'Photo' }).click();
  await expect(rows(page).getByRole('button', { name: 'Check this photo' })).toBeVisible();
});

test('the helper model missing offers its download, not a check', async ({ page }) => {
  await open(page, scenario({ modelMissing: 9_000_000 }));
  await expect(
    rows(page).getByRole('button', { name: /^Check this photo · .* download$/ }),
  ).toBeVisible();
});
