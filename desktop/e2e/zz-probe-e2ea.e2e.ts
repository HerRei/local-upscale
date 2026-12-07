import { test, type Page } from '@playwright/test';
import { writeFileSync } from 'node:fs';
import { openApp, showPane } from './app';
import { asPhoto, dim, glass, grainy, lettered, ready, strength, video, cutout, shaky, empty } from './fixtures';
import type { Scenario } from './fake-host';

const OUT = '/private/tmp/claude-501/s/494078488084/scratchpad/fix/e2eA/probe';

async function dump(page: Page, scenario: Scenario, name: string, act?: (page: Page) => Promise<void>) {
  await openApp(page, scenario);
  await showPane(page, 'enhance');
  await page.waitForTimeout(500);
  const notNow = page.getByRole('button', { name: 'Not now' });
  if (await notNow.isVisible()) await notNow.click();
  const parts: string[] = [];
  if (act) await act(page);
  await page.waitForTimeout(300);
  parts.push('== aria (enhance)\n' + (await page.locator('.inspector-scroll').ariaSnapshot()));
  parts.push('== foot\n' + (await page.locator('.panel-foot').ariaSnapshot()));
  parts.push('== foot title: ' + (await page.locator('.foot-plan').getAttribute('title').catch(() => 'n/a')));
  parts.push('== status\n' + (await page.locator('.status-actions').ariaSnapshot().catch(() => 'n/a')));
  writeFileSync(`${OUT}-${name}.txt`, parts.join('\n\n'));
}

const fixBox = (page: Page, name: string) => page.getByRole('checkbox', { name, exact: true });

test('probe photo2', async ({ page }) => {
  await dump(page, asPhoto(ready), 'photo2', async (p) => {
    await p.locator('.foot-plan').click();
  });
});
test('probe noise', async ({ page }) => {
  await dump(page, asPhoto(strength), 'noise', async (p) => {
    await fixBox(p, 'Noise').check();
  });
});
test('probe glass', async ({ page }) => {
  await dump(page, asPhoto(glass), 'glass', async (p) => {
    await fixBox(p, 'Reflections').check();
  });
});
test('probe dim', async ({ page }) => {
  await dump(page, asPhoto(dim), 'dim', async (p) => {
    await fixBox(p, 'Low light').check();
  });
});
test('probe grainy', async ({ page }) => {
  await dump(page, asPhoto(grainy), 'grainy');
});
test('probe lettered', async ({ page }) => {
  await dump(page, asPhoto(lettered), 'lettered');
});
test('probe video', async ({ page }) => {
  await dump(page, video, 'video');
});
test('probe cutout', async ({ page }) => {
  await dump(page, asPhoto(cutout), 'cutout');
});
test('probe shaky', async ({ page }) => {
  await dump(page, shaky, 'shaky', async (p) => {
    await fixBox(p, 'Stabilise').check();
  });
});
test('probe empty', async ({ page }) => {
  await dump(page, empty, 'empty');
});
