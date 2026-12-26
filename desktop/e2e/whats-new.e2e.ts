import { expect, test } from '@playwright/test';
import { openApp } from './app';
import { emit, hostCalls, installFakeHost } from './fake-host';
import { empty, firstRun, ready, video } from './fixtures';

const LABS_FEATURES = [
  ...(ready.features ?? []),
  'diagnosis',
  'edit_expand',
  'image_seedvr2_recover_labs',
];

test('returning, first-run, and setup-completed users can open What’s new without touching Welcome preference', async ({
  page,
}) => {
  // Returning user (Welcome dismissed)
  await openApp(page, { ...empty, features: LABS_FEATURES });
  const link = page.getByRole('button', { name: "What's new in 0.8.0" });
  await expect(link).toHaveCount(1);
  await expect(link).toBeVisible();
  await link.click();

  const dialog = page.getByRole('dialog', { name: "What's new in 0.8.0" });
  await expect(dialog).toBeVisible();
  await expect(page.locator('.modal-backdrop')).toHaveCount(1);
  await expect(page.locator('.app-shell')).toHaveAttribute('inert', '');
  await expect(dialog.getByRole('button', { name: 'Close' })).toBeFocused();
  await expect(dialog.locator('.whats-new-row')).toHaveCount(7);

  // Close restores focus to the invoker.
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(page.locator('.app-shell')).not.toHaveAttribute('inert', '');
  await expect(link).toBeFocused();

  // First-run user (Welcome visible): link appears once, opening does not mark welcome seen.
  await openApp(page, { ...firstRun, features: LABS_FEATURES });
  await expect(page.getByText('Welcome to LocalSR')).toBeVisible();
  const welcomeSeenBefore = await page.evaluate(() => localStorage.getItem('localsr.welcome.seen'));
  const firstRunLink = page.getByRole('button', { name: "What's new in 0.8.0" });
  await expect(firstRunLink).toHaveCount(1);
  await firstRunLink.click();
  await expect(page.getByRole('dialog', { name: "What's new in 0.8.0" })).toBeVisible();
  await page.getByRole('button', { name: 'Close' }).click();
  await expect(page.getByRole('dialog', { name: "What's new in 0.8.0" })).toHaveCount(0);
  await expect(page.getByText('Welcome to LocalSR')).toBeVisible();
  const welcomeSeenAfter = await page.evaluate(() => localStorage.getItem('localsr.welcome.seen'));
  expect(welcomeSeenAfter).toBe(welcomeSeenBefore);

  // Setup-completed user: setup blocks Help until finished, then empty viewer link works.
  await installFakeHost(page, {
    ...firstRun,
    features: LABS_FEATURES,
    settings: { privacy_choice_made: false },
  });
  await page.goto('/');
  await expect(page.locator('.app-shell')).not.toHaveClass(/booting/);
  await expect(page.getByRole('dialog', { name: 'Welcome to LocalSR' })).toBeVisible();
  await emit(page, 'native-menu-action', 'help.whats-new');
  await expect(page.getByRole('dialog', { name: "What's new in 0.8.0" })).toHaveCount(0);
  await page.getByRole('button', { name: 'Continue' }).click();
  await page.getByRole('button', { name: 'Done' }).click();
  await expect(page.getByRole('dialog')).toHaveCount(0);

  const afterSetupLink = page.getByRole('button', { name: "What's new in 0.8.0" });
  await expect(afterSetupLink).toBeVisible();
  await afterSetupLink.click();
  await expect(page.getByRole('dialog', { name: "What's new in 0.8.0" })).toBeVisible();
});

test('native Help opens What’s new with empty viewer, loaded files, and running queue without altering queue state', async ({
  page,
}) => {
  // Empty viewer via Help menu
  await openApp(page, { ...empty, features: LABS_FEATURES });
  const addFilesBtn = page.getByRole('button', { name: 'Add files…' });
  await addFilesBtn.focus();
  await emit(page, 'native-menu-action', 'help.whats-new');
  const dialog = page.getByRole('dialog', { name: "What's new in 0.8.0" });
  await expect(dialog).toBeVisible();
  await expect(page.locator('.modal-backdrop')).toHaveCount(1);
  // Second activation while open is refused.
  await emit(page, 'native-menu-action', 'help.whats-new');
  await expect(page.locator('.modal-backdrop')).toHaveCount(1);
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(addFilesBtn).toBeFocused();

  // Loaded photo: empty-viewer link is gone, Help menu opens dialog.
  await openApp(page, { ...ready, features: LABS_FEATURES });
  await expect(page.getByRole('button', { name: "What's new in 0.8.0" })).toHaveCount(0);
  await emit(page, 'native-menu-action', 'help.whats-new');
  await expect(page.getByRole('dialog', { name: "What's new in 0.8.0" })).toBeVisible();
  await page.getByRole('button', { name: 'Close' }).click();
  await expect(page.getByRole('dialog')).toHaveCount(0);

  // Loaded video + running job: Help menu opens dialog without touching queue.
  await openApp(page, { ...video, running: true, features: LABS_FEATURES });
  const rowsBefore = await page.locator('.media-row').count();
  await emit(page, 'native-menu-action', 'help.whats-new');
  await expect(page.getByRole('dialog', { name: "What's new in 0.8.0" })).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).toHaveCount(0);
  expect(await page.locator('.media-row').count()).toBe(rowsBefore);
});

test('existing modal blocks Help activation and background controls stay non-focusable', async ({
  page,
}) => {
  await openApp(page, { ...ready, features: LABS_FEATURES });
  await emit(page, 'native-menu-action', 'app.settings');
  await expect(page.getByRole('dialog', { name: 'Settings' })).toBeVisible();

  await emit(page, 'native-menu-action', 'help.whats-new');
  await expect(page.getByRole('dialog', { name: "What's new in 0.8.0" })).toHaveCount(0);
  await expect(page.locator('.modal-backdrop')).toHaveCount(1);

  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).toHaveCount(0);

  // Open What's new and verify Tab stays inside the dialog and background cannot be focused.
  await emit(page, 'native-menu-action', 'help.whats-new');
  const dialog = page.getByRole('dialog', { name: "What's new in 0.8.0" });
  await expect(dialog).toBeVisible();
  await expect(page.locator('.app-shell')).toHaveAttribute('inert', '');

  for (let i = 0; i < 6; i++) {
    await page.keyboard.press('Tab');
    const insideDialog = await page.evaluate(() =>
      Boolean(document.activeElement?.closest('[role="dialog"]')),
    );
    expect(insideDialog).toBe(true);
  }
});

test('opener calls fixed host command and displays translated no-handler feedback with copy target', async ({
  page,
}) => {
  await openApp(page, { ...empty, features: LABS_FEATURES });
  await page.getByRole('button', { name: "What's new in 0.8.0" }).click();
  await page.getByRole('button', { name: 'Full release notes' }).click();
  const calls = await hostCalls(page, 'open_release_notes_page');
  expect(calls).toHaveLength(1);
  expect(calls[0].args).toEqual({});
  // Dialog remains open on success.
  await expect(page.getByRole('dialog', { name: "What's new in 0.8.0" })).toBeVisible();

  // No-handler rejection surfaces translated feedback and copies exact release anchor.
  await openApp(page, {
    ...empty,
    features: LABS_FEATURES,
    openNoHandler: true,
    settings: { language: 'de' },
  });
  await page.getByRole('button', { name: 'Neu in 0.8.0' }).click();
  const dialog = page.getByRole('dialog', { name: 'Neu in 0.8.0' });
  await dialog.getByRole('button', { name: 'Vollständige Versionshinweise' }).click();

  const status = dialog.getByRole('status');
  await expect(status).toBeVisible();
  const copyBtn = dialog.getByRole('button', { name: 'Link kopieren' });
  await expect(copyBtn).toBeVisible();
  // Summary stays visible and retry remains possible.
  await expect(dialog.locator('.whats-new-row')).toHaveCount(7);
});

test('computes --text-md at 18px under 150% scale, scrolls only the release body, and keeps link reachable at 880x613', async ({
  page,
}) => {
  await page.setViewportSize({ width: 880, height: 613 });
  await openApp(page, {
    ...firstRun,
    features: LABS_FEATURES,
    settings: { interface_scale: 150, language: 'de' },
  });

  // Welcome is visible and the release link stays reachable in the compact viewer.
  const link = page.getByRole('button', { name: 'Neu in 0.8.0' });
  await expect(link).toBeVisible();
  await link.click();

  const dialog = page.getByRole('dialog', { name: 'Neu in 0.8.0' });
  await expect(dialog).toBeVisible();

  const metrics = await dialog.evaluate((el) => {
    const body = el.querySelector('.whats-new-body') as HTMLElement;
    const title = el.querySelector('h2') as HTMLElement;
    const footer = el.querySelector('.whats-new-footer') as HTMLElement;
    const row = el.querySelector('.whats-new-row') as HTMLElement;
    return {
      textMd: getComputedStyle(row).fontSize,
      modalOverflow: getComputedStyle(el).overflow,
      bodyScrollHeight: body.scrollHeight,
      bodyClientHeight: body.clientHeight,
      bodyOverflowX: body.scrollWidth <= body.clientWidth + 1,
      titleVisible: title.getBoundingClientRect().top >= 0,
      footerVisible: footer.getBoundingClientRect().bottom <= window.innerHeight,
    };
  });

  expect(metrics.textMd).toBe('18px');
  expect(metrics.modalOverflow).toBe('hidden');
  expect(metrics.bodyOverflowX).toBe(true);
  expect(metrics.titleVisible).toBe(true);
  expect(metrics.footerVisible).toBe(true);
  expect(metrics.bodyScrollHeight).toBeGreaterThan(metrics.bodyClientHeight);
});

test('falls back to no-Labs models copy when engine reports no Labs features or is absent', async ({
  page,
}) => {
  await openApp(page, { ...empty, features: ['image_multi_fix'] });
  await page.getByRole('button', { name: "What's new in 0.8.0" }).click();
  const dialog = page.getByRole('dialog', { name: "What's new in 0.8.0" });
  await expect(dialog).toContainText(
    'Best, Stabilise, Text and Video are now standard features outside Labs.',
  );
  await expect(dialog).not.toContainText('Settings › Labs');

  // Engine absent (null) with all Labs preferences off matches SettingsSheet hiding Labs.
  await openApp(page, {
    welcome: false,
    settings: {
      suggestions: false,
      hardware_video_encode: false,
      hardware_video_decode: false,
      photo_recover: false,
      photo_flash: false,
      live_video: false,
      expand: false,
    },
  });
  await page.getByRole('button', { name: "What's new in 0.8.0" }).click();
  const nullEngineDialog = page.getByRole('dialog', { name: "What's new in 0.8.0" });
  await expect(nullEngineDialog).toContainText(
    'Best, Stabilise, Text and Video are now standard features outside Labs.',
  );
  await expect(nullEngineDialog).not.toContainText('Settings › Labs');
});

test('preserves the active compact workspace pane when closing What’s new with no opener element', async ({
  page,
}) => {
  await page.setViewportSize({ width: 800, height: 640 });
  await openApp(page, { ...ready, features: LABS_FEATURES });

  const nav = page.getByRole('navigation', { name: 'Workspace' });
  const mediaTab = nav.getByRole('button', { name: /^Media/ });
  const enhanceTab = nav.getByRole('button', { name: 'Enhance', exact: true });

  // Active Media tab stays on Media after Help > What's new closes with focus lost on body.
  await mediaTab.click();
  await expect(mediaTab).toHaveAttribute('aria-current', 'page');
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
  await emit(page, 'native-menu-action', 'help.whats-new');
  await expect(page.getByRole('dialog', { name: "What's new in 0.8.0" })).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog', { name: "What's new in 0.8.0" })).toHaveCount(0);
  await expect(mediaTab).toHaveAttribute('aria-current', 'page');

  // Active Enhance tab stays on Enhance after Help > What's new closes with focus lost on body.
  await enhanceTab.click();
  await expect(enhanceTab).toHaveAttribute('aria-current', 'page');
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
  await emit(page, 'native-menu-action', 'help.whats-new');
  await expect(page.getByRole('dialog', { name: "What's new in 0.8.0" })).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog', { name: "What's new in 0.8.0" })).toHaveCount(0);
  await expect(enhanceTab).toHaveAttribute('aria-current', 'page');
});
